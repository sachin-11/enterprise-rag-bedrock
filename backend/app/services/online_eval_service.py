"""Scores a sample of live answers with an LLM judge, after the user has them.

The offline eval (app/evaluation) needs a reference answer. Live questions have
none, so this checks what can be judged without one: does the retrieved text
support the answer, does the answer address the question, and does it give the requested fact.

Off unless ONLINE_EVAL_SAMPLE_RATE is above 0. The judge defaults to the app's
own LLM provider, so document text goes to no new third party.

Scores are stored as feedback on the answer's LangSmith run, like 👍/👎. The
daily cap and the alert window are kept in memory: they are per process and
start over on a restart.
"""

from __future__ import annotations

import asyncio
import json
import logging
import random
import time
from collections import defaultdict, deque
from datetime import date, datetime, timezone
from functools import lru_cache

from fastapi.concurrency import run_in_threadpool
from langsmith import Client
from pydantic import BaseModel

from app.core.config import settings
from app.core.llm import get_chat_llm
from app.evaluation.judge import DATA_NOTICE, ask_judge
from app.services import admin_cache, audit_service
from app.services.bedrock_kb_service import KBRetrievalResult
from app.services.notification_service import notify_org_admins

logger = logging.getLogger(__name__)

# Run metadata that lets the dashboard find scored answers.
SAMPLED_TAG = "online_eval"
GROUNDED_KEY = "online_grounded"
RELEVANT_KEY = "online_relevant"
ANSWERED_KEY = "online_answered"

JUDGE_TIMEOUT_SECONDS = 60.0
# Alert when fewer than this share of an organization's last ALERT_WINDOW
# scored answers are grounded. The judge itself wrongly flags some good answers
# (3 of 36 when checked on eval answers with gpt-5.4-mini), so 100% is not normal.
ALERT_WINDOW = 20
ALERT_BELOW = 0.8
ALERT_COOLDOWN_SECONDS = 24 * 3600.0

_PROMPT = f"""\
You check an assistant's answer against the document excerpts it was given. earlier_messages only \
show what a follow-up question refers to.
- unsupported_claims: each factual claim about the documents' subject that the excerpts do not \
support, quoted briefly. Use only the excerpts, not your own knowledge. Statements about \
what the excerpts do or don't say, and suggestions such as whom to ask, are not claims. Empty list if \
everything is supported.
- relevant: true if the answer addresses the question that was asked, including by saying the \
information is not available.
- gives_requested_fact: true only if the answer states the specific information the question asks \
for. False if it says that information is missing, however many related facts it adds.
{DATA_NOTICE}
Format: {{"unsupported_claims": [], "relevant": true, "gives_requested_fact": true}}"""


class LiveVerdict(BaseModel):
    unsupported_claims: list[str]
    relevant: bool
    gives_requested_fact: bool


_scored_today: dict[date, int] = {}
_recent_grounded: dict[str, deque[bool]] = defaultdict(lambda: deque(maxlen=ALERT_WINDOW))
_last_alert_at: dict[str, float] = {}


@lru_cache
def _judge_llm():
    return get_chat_llm("judge", temperature=0.0, provider=settings.online_eval_judge_provider or None)


@lru_cache
def _langsmith_client() -> Client:
    return Client(api_key=settings.langsmith_api_key)


def should_sample() -> bool:
    """Decided before the answer is generated, so it can't depend on how it turned out."""
    if random.random() >= settings.online_eval_sample_rate:
        return False
    today = datetime.now(timezone.utc).date()
    used = _scored_today.get(today, 0)
    if used >= settings.online_eval_max_per_day:
        return False
    _scored_today.clear()
    _scored_today[today] = used + 1
    return True


async def score_answer(
    tenant_id: str,
    run_id: str,
    question: str,
    answer: str,
    evidence: list[KBRetrievalResult],
    earlier_messages: list[dict],
) -> None:
    """Never raises: this runs after the response and must not disturb anything."""
    try:
        payload = {
            "earlier_messages": [m["content"][:1000] for m in earlier_messages],  # for "what about 2024?"
            "question": question,
            "excerpts": [chunk.text for chunk in evidence],
            "answer": answer,
        }
        verdict = await asyncio.wait_for(
            ask_judge(_judge_llm(), _PROMPT, payload, LiveVerdict), JUDGE_TIMEOUT_SECONDS
        )
        if verdict is None:
            return  # the judge failed; an unscored answer must not look like a bad one
        await run_in_threadpool(_save, run_id, verdict)
        await run_in_threadpool(admin_cache.invalidate, tenant_id)
        await _alert_if_low(tenant_id, run_id, grounded=not verdict.unsupported_claims)
    except Exception:
        logger.warning("Online eval failed (tenant=%s run=%s)", tenant_id, run_id, exc_info=True)


def _save(run_id: str, verdict: LiveVerdict) -> None:
    client = _langsmith_client()
    comment = json.dumps(verdict.unsupported_claims, ensure_ascii=False) if verdict.unsupported_claims else None
    client.create_feedback(run_id=run_id, key=GROUNDED_KEY, score=not verdict.unsupported_claims, comment=comment)
    client.create_feedback(run_id=run_id, key=RELEVANT_KEY, score=verdict.relevant)
    client.create_feedback(run_id=run_id, key=ANSWERED_KEY, score=verdict.gives_requested_fact)


async def _alert_if_low(tenant_id: str, run_id: str, grounded: bool) -> None:
    recent = _recent_grounded[tenant_id]
    recent.append(grounded)
    rate = sum(recent) / len(recent)
    if len(recent) < ALERT_WINDOW or rate >= ALERT_BELOW:
        return
    last = _last_alert_at.get(tenant_id)
    if last is not None and time.monotonic() - last < ALERT_COOLDOWN_SECONDS:
        return
    _last_alert_at[tenant_id] = time.monotonic()

    summary = (
        f"Only {sum(recent)} of the last {ALERT_WINDOW} checked answers were fully supported by your documents "
        f"(alert level: below {ALERT_BELOW:.0%})."
    )
    notified = await notify_org_admins(
        tenant_id,
        "Answer quality has dropped",
        f"{summary} The admin dashboard lists the answers under Live answer quality.",
    )
    await run_in_threadpool(
        audit_service.log_event,
        tenant_id,
        audit_service.SYSTEM_ACTOR_USER_ID,
        "Live answer quality check",
        audit_service.ACTION_QUALITY_ALERT,
        run_id,
        f"{summary} Notified: {', '.join(notified) or 'no admin (send failed)'}.",
        len(notified),
    )
