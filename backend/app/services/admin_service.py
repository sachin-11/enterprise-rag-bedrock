"""Org-scoped diagnostics for the per-organization admin dashboard.

Reads come from LangSmith (cost/latency/error data — see app/api/chat.py's
metadata tagging on every chat_query_pipeline run). LangSmith is slow and
limits how often it can be asked, so they go through run_history_service's
copy in Postgres when it is on, and through admin_cache otherwise. Org-membership
actions (list/suspend/unsuspend) live in auth_service.py since they're
Cognito operations, not LangSmith ones — this module doesn't duplicate them.
"""

from __future__ import annotations

import bisect
import json
import statistics
import threading
import time
import uuid
from collections import defaultdict
from collections.abc import Callable, Collection
from dataclasses import dataclass, field
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from itertools import islice
from typing import Any, TypeVar

from langsmith import Client
from langsmith.schemas import Feedback
from urllib3.util import Retry

from app.core.config import settings
from app.core.timing import TimedSession
from app.db.models.run_history import RunRecord
from app.models.admin import (
    ErrorRow,
    FeedbackTrendPoint,
    KnowledgeGapRow,
    LatencyBucketRow,
    LiveAnswerRow,
    LiveQualityResponse,
    OrgStatsResponse,
    WatchdogStatsResponse,
)
from app.models.eval_case import DownvotedAnswer
from app.services import admin_cache, audit_service, run_history_service
from app.services.online_eval_service import GROUNDED_KEY, ANSWERED_KEY, RELEVANT_KEY
from app.services.feedback_service import FEEDBACK_KEY
from app.services.run_history_service import LANGSMITH_PAGE_SIZE, PIPELINE_RUN_NAME, RUN_FIELDS

T = TypeVar("T")
LANGSMITH_APP_BASE_URL = "https://smith.langchain.com"
# Safety cap against an org with unbounded query volume turning a stats
# request into an unbounded fetch — good enough for a v1 admin dashboard.
# Applied client-side via itertools.islice, NOT as list_runs(limit=...): the
# SDK forwards `limit` straight through as the /runs/query page size with no
# internal chunking, and the API rejects anything over LANGSMITH_PAGE_SIZE.
MAX_RUNS_PER_QUERY = 5000
# Downvoted answers whose text is read ahead: the 20 shown, and those that follow as they are reviewed.
ANSWERS_READ_AHEAD = 40
# How long the panels of one page load share the runs they downloaded.
SHARE_RUNS_SECONDS = 60


class AdminError(Exception):
    """Raised for expected admin-service failures (run not found, wrong org, etc)."""


@dataclass
class UserBreakdownStats:
    query_count: int = 0
    total_cost: float = 0.0
    latencies_s: list[float] = field(default_factory=list)

    @property
    def avg_latency_s(self) -> float | None:
        return statistics.mean(self.latencies_s) if self.latencies_s else None


@lru_cache
def _langsmith_client() -> Client:
    # Cached for the same reason the ChatOpenAI clients are elsewhere in this
    # codebase — reuse the HTTP connection pool instead of a fresh one per call.
    return Client(
        api_key=settings.langsmith_api_key,
        session=TimedSession(),
        timeout_ms=(3_000, 15_000),
        # Waits as long as a 429 asks for, so callers should go through admin_cache.
        retry_config=Retry(
            total=2,
            status_forcelist=[429, 500, 502, 503, 504],
            allowed_methods=None,
            backoff_factor=0.5,
            raise_on_status=False,
        ),
    )


@lru_cache
def _project_id() -> str:
    # The SDK looks a project name up again for every query.
    return str(_langsmith_client().read_project(project_name=settings.langsmith_project).id)


def _tenant_filter(tenant_id: str) -> str:
    # tenant_id is always a Cognito group name already constrained by
    # ORG_SLUG_PATTERN at signup (app/models/user.py) — never raw,
    # unvalidated user input reaching this string.
    return (
        f'and(eq(name, "{PIPELINE_RUN_NAME}"), '
        f'eq(metadata_key, "tenant_id"), eq(metadata_value, "{tenant_id}"))'
    )


def _latency_stats(latencies_s: list[float]) -> tuple[float, float, float, float]:
    """Returns (avg, p50, p95, p99). All zero if there's no latency data yet."""
    if not latencies_s:
        return 0.0, 0.0, 0.0, 0.0
    if len(latencies_s) == 1:
        only = latencies_s[0]
        return only, only, only, only

    avg = statistics.mean(latencies_s)
    p50 = statistics.median(latencies_s)
    quantiles_100 = statistics.quantiles(latencies_s, n=100)
    p95 = quantiles_100[94]
    p99 = quantiles_100[98]
    return avg, p50, p95, p99


# Upper edge (seconds) of each bucket but the last, which catches everything
# above LATENCY_BUCKET_EDGES_S[-1]. Picked around a "fast/ok/slow/very slow"
# split for a streamed RAG answer rather than generic round numbers — a
# real deployment with different latency characteristics should retune these.
LATENCY_BUCKET_EDGES_S = [0.3, 0.8, 2.0, 5.0]
LATENCY_BUCKET_LABELS = ["<300ms", "300ms–800ms", "800ms–2s", "2s–5s", ">5s"]


def _latency_histogram(latencies_s: list[float]) -> list[LatencyBucketRow]:
    """How many queries fell into each latency bucket — the answer to "how
    many users waited how long", which a single percentile number can't show
    (e.g. a fine p50/p95 can still hide a small but real slow tail)."""
    counts = [0] * len(LATENCY_BUCKET_LABELS)
    for value in latencies_s:
        counts[bisect.bisect_right(LATENCY_BUCKET_EDGES_S, value)] += 1

    total = len(latencies_s)
    return [
        LatencyBucketRow(label=label, count=count, percentage=(count / total) if total else 0.0)
        for label, count in zip(LATENCY_BUCKET_LABELS, counts)
    ]


def _ratings(rows: list[RunRecord]) -> tuple[int, float]:
    """Returns (feedback_count, positive_rate).

    A run can be rated more than once (see feedback_service.py's known v1
    gap — a reload doesn't know a run was already rated) — every submission
    counts individually here, same as LangSmith's own feedback tab does.
    """
    count = sum(row.rating_count for row in rows)
    return count, (sum(row.positive_count for row in rows) / count if count else 0.0)


@dataclass
class _SharedRuns:
    lock: threading.Lock = field(default_factory=threading.Lock)
    fetched_at: float = float("-inf")
    since: datetime | None = None
    rows: list[RunRecord] = field(default_factory=list)  # newest first


_shared_runs: defaultdict[str, _SharedRuns] = defaultdict(_SharedRuns)


def _fetch_runs(tenant_id: str, since: datetime) -> list[RunRecord]:
    """The organization's runs from LangSmith, newest first.

    The panels of a page ask for the same runs over different periods. Each
    waits for the one before it and downloads only the older runs it lacks,
    because separate downloads exceed LangSmith's rate limit.
    """
    shared = _shared_runs[tenant_id]
    with shared.lock:
        if time.monotonic() - shared.fetched_at > SHARE_RUNS_SECONDS:
            shared.since, shared.rows = None, []
        if shared.since is None or since < shared.since:
            run_filter = _tenant_filter(tenant_id)
            if shared.since is not None:
                run_filter = f'and({run_filter}, lt(start_time, "{shared.since.isoformat()}"))'
            rows = _langsmith_client().list_runs(
                project_id=_project_id(), filter=run_filter, start_time=since, select=RUN_FIELDS
            )
            older = islice(rows, max(0, MAX_RUNS_PER_QUERY - len(shared.rows)))
            shared.rows = shared.rows + [run_history_service.to_record(row) for row in older]
            if shared.since is None:
                shared.fetched_at = time.monotonic()
            shared.since = since
        return [row for row in shared.rows if row.start_time >= since]


def _summarize_runs(
    tenant_id: str,
    name: str,
    window: timedelta,
    summarize: Callable[[list[RunRecord]], T],
    result_type: Any,
    **params: Any,
) -> T:
    """`summarize` applied to the runs of the last `window`. `params` are the other values it depends on."""
    rows = run_history_service.read(tenant_id, datetime.now(timezone.utc) - window, MAX_RUNS_PER_QUERY)
    if rows is not None:
        return summarize(rows)
    return admin_cache.get(
        tenant_id,
        name,
        {"days": window.days, **params},
        lambda: summarize(_fetch_runs(tenant_id, datetime.now(timezone.utc) - window)),
        result_type,
    )


def get_org_stats(tenant_id: str, days: int = 7) -> OrgStatsResponse:
    return _summarize_runs(tenant_id, "stats", timedelta(days=days), _org_stats, OrgStatsResponse)


def _org_stats(rows: list[RunRecord]) -> OrgStatsResponse:
    query_count = len(rows)
    error_count = sum(1 for row in rows if row.is_error)
    total_cost = sum(row.total_cost for row in rows)
    latencies_s = [(row.end_time - row.start_time).total_seconds() for row in rows if row.end_time is not None]
    avg_latency_s, p50_latency_s, p95_latency_s, p99_latency_s = _latency_stats(latencies_s)
    latency_histogram = _latency_histogram(latencies_s)
    feedback_count, feedback_positive_rate = _ratings(rows)

    # cache_hit is only tagged once _run_rag_pipeline reaches the lookup
    # (i.e. not on a guardrail-blocked query, which returns before that
    # point) — the denominator is runs that actually got a cache verdict,
    # not every run in the window.
    cache_rows = [row for row in rows if row.cache_hit is not None]
    cache_hits = [row for row in cache_rows if row.cache_hit]
    cache_misses = [row for row in cache_rows if not row.cache_hit]

    cache_hit_count = len(cache_hits)
    cache_hit_rate = (cache_hit_count / len(cache_rows)) if cache_rows else 0.0

    # A cache hit costs ~$0 (no LLM call) by construction — the number worth
    # showing an admin is what those hits would have cost as real pipeline
    # runs, estimated from what this org's own actual misses cost on
    # average in the same window. 0 with no miss data yet to estimate from
    # (rather than guessing), not because caching saved nothing.
    miss_total_cost = sum(row.total_cost for row in cache_misses)
    avg_miss_cost = (miss_total_cost / len(cache_misses)) if cache_misses else 0.0
    estimated_cost_saved = avg_miss_cost * cache_hit_count

    return OrgStatsResponse(
        query_count=query_count,
        error_count=error_count,
        error_rate=(error_count / query_count) if query_count else 0.0,
        total_cost=total_cost,
        avg_latency_s=avg_latency_s,
        p50_latency_s=p50_latency_s,
        p95_latency_s=p95_latency_s,
        p99_latency_s=p99_latency_s,
        latency_histogram=latency_histogram,
        feedback_count=feedback_count,
        feedback_positive_rate=feedback_positive_rate,
        cache_hit_count=cache_hit_count,
        cache_hit_rate=cache_hit_rate,
        estimated_cost_saved=estimated_cost_saved,
    )


def get_feedback_trend(tenant_id: str, weeks: int = 8) -> list[FeedbackTrendPoint]:
    """Feedback-positive-rate bucketed into `weeks` rolling 7-day windows,
    oldest first, ending now.

    get_org_stats() only ever computes one window's aggregate rate — on its
    own that can't answer "did satisfaction actually drop versus last week",
    since there's nothing in that single number to compare against. This
    buckets the same underlying LangSmith runs by week instead, so a drop
    (e.g. investigating a regression after shipping a change) is visible
    directly as a trend rather than requiring someone to have written down
    last week's number themselves.
    """
    return _summarize_runs(
        tenant_id,
        "feedback-trend",
        timedelta(weeks=weeks),
        lambda rows: _feedback_trend(rows, weeks),
        list[FeedbackTrendPoint],
    )


def _feedback_trend(rows: list[RunRecord], weeks: int) -> list[FeedbackTrendPoint]:
    now = datetime.now(timezone.utc)
    # Bucketed by "how many whole 7-day periods before now", not calendar
    # weeks — consistent with how every other lookback here (`days`) is
    # already a rolling window ending now, not calendar-aligned.
    buckets: dict[int, list[RunRecord]] = defaultdict(list)
    for row in rows:
        week_index = min((now - row.start_time).days // 7, weeks - 1)
        buckets[week_index].append(row)

    points = []
    for week_index in range(weeks - 1, -1, -1):
        week_rows = buckets.get(week_index, [])
        feedback_count, positive_rate = _ratings(week_rows)
        week_end = now - timedelta(days=7 * week_index)
        week_start = week_end - timedelta(days=7)
        points.append(
            FeedbackTrendPoint(
                week_start=week_start,
                week_end=week_end,
                query_count=len(week_rows),
                feedback_count=feedback_count,
                feedback_positive_rate=positive_rate,
            )
        )
    return points


def get_recent_errors(tenant_id: str, limit: int = 20) -> list[ErrorRow]:
    client = _langsmith_client()

    rows = list(
        client.list_runs(
            project_id=_project_id(),
            filter=_tenant_filter(tenant_id),
            error=True,
            select=["id", "error", "start_time", "app_path"],
            limit=min(limit, LANGSMITH_PAGE_SIZE),
        )
    )
    rows.sort(key=lambda row: row.start_time or datetime.min.replace(tzinfo=timezone.utc), reverse=True)

    return [
        ErrorRow(
            run_id=str(row.id),
            error=row.error or "Unknown error",
            start_time=row.start_time,
            langsmith_url=f"{LANGSMITH_APP_BASE_URL}{row.app_path}" if row.app_path else LANGSMITH_APP_BASE_URL,
        )
        for row in rows
    ]


def get_user_breakdown(tenant_id: str, days: int = 7) -> dict[str, UserBreakdownStats]:
    """Per-user_id cost/latency breakdown within one org.

    LangSmith's filter grammar only supports one metadata_key/metadata_value
    pair per query, so this can't also filter by user_id server-side — it
    fetches every tenant-scoped run once (same base filter as
    get_org_stats) and groups by the user_id metadata client-side instead.
    """
    return _summarize_runs(
        tenant_id, "users", timedelta(days=days), _user_breakdown, dict[str, UserBreakdownStats]
    )


def _user_breakdown(rows: list[RunRecord]) -> dict[str, UserBreakdownStats]:
    breakdown: dict[str, UserBreakdownStats] = {}
    for row in rows:
        stats = breakdown.setdefault(row.user_id or "unknown", UserBreakdownStats())
        stats.query_count += 1
        stats.total_cost += row.total_cost
        if row.end_time is not None:
            stats.latencies_s.append((row.end_time - row.start_time).total_seconds())
    return breakdown


def get_knowledge_gaps(tenant_id: str, days: int = 30, limit: int = 20) -> list[KnowledgeGapRow]:
    """Questions for which no retrieved chunk was clearly relevant — a hint at
    "what's missing from our docs."

    Uses the strong_source_count metadata tagged in chat.py's
    _run_rag_pipeline (see GAP_RELEVANCE_SCORE there for its accuracy), not a
    text match for phrases like "I don't know". Runs without that tag (older
    runs, cache hits) use source_count. Same client-side-grouping constraint
    as get_user_breakdown: the filter grammar only supports one
    metadata_key/metadata_value pair per query, so this can't filter by
    a count server-side alongside the tenant filter.

    Grouping is by exact (lowercased, stripped) query text — a real-world
    limitation: "What's our refund policy?" and "refund policy?" count as
    two different gaps rather than one. Good enough to point an admin at
    the right area; not a semantic-similarity clustering pass.
    """
    return _summarize_runs(
        tenant_id,
        "knowledge-gaps",
        timedelta(days=days),
        lambda rows: _knowledge_gaps(rows, limit),
        list[KnowledgeGapRow],
        limit=limit,
    )


def _knowledge_gaps(rows: list[RunRecord], limit: int) -> list[KnowledgeGapRow]:
    gaps: dict[str, dict] = {}
    for row in rows:
        if not row.gap_question:
            continue
        entry = gaps.setdefault(
            row.gap_question.lower(), {"query": row.gap_question, "count": 0, "last_asked": row.start_time}
        )
        entry["count"] += 1
        entry["last_asked"] = max(entry["last_asked"], row.start_time)

    ranked = sorted(gaps.values(), key=lambda entry: (entry["count"], entry["last_asked"]), reverse=True)
    return [
        KnowledgeGapRow(query=entry["query"], occurrence_count=entry["count"], last_asked=entry["last_asked"])
        for entry in ranked[:limit]
    ]


def _answer_texts(client: Client, run_ids: list[str]) -> dict[str, str]:
    """Reads outputs for only these runs: they also hold the sources, so are large."""
    if not run_ids:
        return {}
    rows = client.list_runs(
        project_id=_project_id(), id=run_ids, select=["id", "outputs"], limit=len(run_ids)
    )
    # The pipeline is a generator, so its output is the list of (kind, payload) events.
    return {
        str(row.id): "".join(data for kind, data in (row.outputs or {}).get("output") or [] if kind in ("token", "guardrail"))
        for row in rows
    }


def get_live_quality(tenant_id: str, days: int = 7, limit: int = 20) -> LiveQualityResponse:
    """Scores that online_eval_service attached to a sample of live answers."""
    return admin_cache.get(
        tenant_id,
        "live-quality",
        {"days": days, "limit": limit},
        lambda: _load_live_quality(tenant_id, days, limit),
        LiveQualityResponse,
    )


def _load_live_quality(tenant_id: str, days: int, limit: int) -> LiveQualityResponse:
    client = _langsmith_client()
    rows = islice(
        client.list_runs(
            project_id=_project_id(),
            filter=f'and({_tenant_filter(tenant_id)}, eq(feedback_key, "{GROUNDED_KEY}"))',
            start_time=datetime.now(timezone.utc) - timedelta(days=days),
            select=["id", "start_time", "inputs", "app_path", "feedback_stats"],
        ),
        MAX_RUNS_PER_QUERY,
    )
    sampled = {str(row.id): row for row in rows}
    scores = {
        run_id: {
            key: bool(row.feedback_stats[key]["avg"])
            for key in (GROUNDED_KEY, RELEVANT_KEY, ANSWERED_KEY)
            if key in row.feedback_stats
        }
        for run_id, row in sampled.items()
    }

    def rate(key: str) -> float | None:
        values = [s[key] for s in scores.values() if key in s]
        return sum(values) / len(values) if values else None

    def is_flagged(run_id: str) -> bool:
        return scores[run_id].get(GROUNDED_KEY) is False or scores[run_id].get(RELEVANT_KEY) is False

    shown = sorted(scores, key=lambda run_id: (is_flagged(run_id), sampled[run_id].start_time), reverse=True)[:limit]

    # The unsupported claims are in the comments, which are needed only for the answers shown.
    unsupported: dict[str, list[str]] = {}
    ungrounded = [run_id for run_id in shown if scores[run_id].get(GROUNDED_KEY) is False]
    if ungrounded:
        for entry in client.list_feedback(run_ids=ungrounded, feedback_key=[GROUNDED_KEY]):
            if entry.comment:
                unsupported[str(entry.run_id)] = json.loads(entry.comment)

    issues: dict[str, list[str]] = {}
    for run_id in shown:
        issues[run_id] = [f"Not supported by the documents: {claim}" for claim in unsupported.get(run_id, [])]
        if scores[run_id].get(RELEVANT_KEY) is False:
            issues[run_id].append("Does not address the question")
    answers = _answer_texts(client, shown)

    return LiveQualityResponse(
        sample_rate=settings.online_eval_sample_rate,
        scored_count=len(scores),
        grounded_rate=rate(GROUNDED_KEY),
        relevant_rate=rate(RELEVANT_KEY),
        answered_rate=rate(ANSWERED_KEY),
        answers=[
            LiveAnswerRow(
                question=(sampled[run_id].inputs or {}).get("query", ""),
                answer=answers.get(run_id, ""),
                grounded=scores[run_id].get(GROUNDED_KEY),
                relevant=scores[run_id].get(RELEVANT_KEY),
                answered=scores[run_id].get(ANSWERED_KEY),
                issues=issues[run_id],
                start_time=sampled[run_id].start_time,
                langsmith_url=f"{LANGSMITH_APP_BASE_URL}{sampled[run_id].app_path or ''}",
            )
            for run_id in shown
        ],
    )


def get_downvoted_answers(
    tenant_id: str, days: int = 30, limit: int = 20, exclude: Collection[str] = ()
) -> list[DownvotedAnswer]:
    """Answers whose latest rating is a thumbs down, newest first."""
    answers = admin_cache.get(
        tenant_id,
        "downvoted",
        {"days": days},
        lambda: _load_downvoted_answers(tenant_id, days, exclude),
        list[DownvotedAnswer],
    )
    # Not part of what is cached, so that a reviewed answer leaves the list at once.
    shown = [answer for answer in answers if answer.run_id not in exclude][:limit]
    missing = sorted(answer.run_id for answer in shown if not answer.answer)
    if missing:
        texts = admin_cache.get(
            tenant_id,
            "answers",
            {"ids": ",".join(missing)},
            lambda: _answer_texts(_langsmith_client(), missing),
            dict[str, str],
        )
        shown = [answer.model_copy(update={"answer": answer.answer or texts.get(answer.run_id, "")}) for answer in shown]
    return shown


def _load_downvoted_answers(tenant_id: str, days: int, reviewed: Collection[str]) -> list[DownvotedAnswer]:
    """All of them, but with the answer's text only for the newest that are not reviewed yet."""
    client = _langsmith_client()
    was_downvoted = f'eq(feedback_key, "{FEEDBACK_KEY}"), eq(feedback_score, 0)'
    rows = islice(
        client.list_runs(
            project_id=_project_id(),
            filter=f"and({_tenant_filter(tenant_id)}, {was_downvoted})",
            start_time=datetime.now(timezone.utc) - timedelta(days=days),
            select=["id", "start_time", "inputs"],
        ),
        MAX_RUNS_PER_QUERY,
    )
    runs = {str(row.id): row for row in rows}

    # A user can change their mind, and each click adds a rating.
    latest: dict[str, Feedback] = {}
    run_ids = list(runs)
    for start in range(0, len(run_ids), LANGSMITH_PAGE_SIZE):
        for entry in client.list_feedback(
            run_ids=run_ids[start : start + LANGSMITH_PAGE_SIZE], feedback_key=[FEEDBACK_KEY]
        ):
            run_id = str(entry.run_id)
            if run_id not in latest or entry.created_at > latest[run_id].created_at:
                latest[run_id] = entry

    downvoted = sorted(
        (run_id for run_id, entry in latest.items() if not entry.score),
        key=lambda run_id: runs[run_id].start_time,
        reverse=True,
    )
    answers = _answer_texts(client, [run_id for run_id in downvoted if run_id not in reviewed][:ANSWERS_READ_AHEAD])
    return [
        DownvotedAnswer(
            run_id=run_id,
            question=(runs[run_id].inputs or {}).get("query", ""),
            answer=answers.get(run_id, ""),
            comment=latest[run_id].comment,
            is_follow_up=bool((runs[run_id].inputs or {}).get("chat_history")),
            asked_at=runs[run_id].start_time,
        )
        for run_id in downvoted
    ]


def get_tenant_run(tenant_id: str, run_id: str) -> tuple[dict, dict]:
    """One run's (inputs, metadata), only if it belongs to tenant_id.

    Re-verifying the run's own tenant_id metadata against the requesting
    admin's tenant_id (not just trusting the run_id) is the actual
    authorization check here: it stops an admin from using a run_id
    belonging to a different organization even if they guess/enumerate one.
    """
    try:
        uuid.UUID(run_id)
    except ValueError as exc:
        # LangSmith's API 422s on a non-UUID id filter rather than returning
        # an empty result — treat it the same as "not found" rather than
        # letting a malformed run_id from a client surface as a 500.
        raise AdminError("Run not found.") from exc

    client = _langsmith_client()
    rows = list(client.list_runs(run_ids=[run_id], select=["inputs", "extra"]))
    if not rows:
        raise AdminError("Run not found.")

    row = rows[0]
    metadata = (row.extra or {}).get("metadata", {}) or {}
    if metadata.get("tenant_id") != tenant_id:
        raise AdminError("Run not found.")  # deliberately the same message as "not found" — no cross-org existence leak

    return row.inputs or {}, metadata


def get_retry_inputs(tenant_id: str, run_id: str) -> dict:
    """Fetches a failed run's original (query, chat_history) so it can be
    re-run as a smoke test — see app/api/admin.py's retry endpoint."""
    inputs, _ = get_tenant_run(tenant_id, run_id)
    return {"query": inputs.get("query", ""), "chat_history": inputs.get("chat_history") or []}


_WATCHDOG_ACTIONS = {
    audit_service.ACTION_AUTO_RETRY_SUCCEEDED,
    audit_service.ACTION_AUTO_RETRY_EXHAUSTED,
    audit_service.ACTION_AUTO_INVESTIGATION_SKIPPED,
}


def get_watchdog_stats(tenant_id: str, days: int = 30) -> WatchdogStatsResponse:
    """Aggregates app/services/error_watchdog_service.py's own audit-log
    entries — how many times it ran, fixed things automatically, gave up
    and escalated, or sat out a cooldown, and how many admins it actually
    reached by email. Read from the audit log (not a separate counter)
    since every investigation already writes exactly one entry there.
    """
    events = audit_service.list_events_for_actions(tenant_id, days, _WATCHDOG_ACTIONS)

    succeeded_count = sum(1 for e in events if e.action == audit_service.ACTION_AUTO_RETRY_SUCCEEDED)
    exhausted_count = sum(1 for e in events if e.action == audit_service.ACTION_AUTO_RETRY_EXHAUSTED)
    skipped_count = sum(1 for e in events if e.action == audit_service.ACTION_AUTO_INVESTIGATION_SKIPPED)
    emails_sent_count = sum(e.notified_count or 0 for e in events if e.action == audit_service.ACTION_AUTO_RETRY_EXHAUSTED)

    total_investigations = succeeded_count + exhausted_count
    success_rate = succeeded_count / total_investigations if total_investigations else 0.0

    return WatchdogStatsResponse(
        total_investigations=total_investigations,
        succeeded_count=succeeded_count,
        exhausted_count=exhausted_count,
        skipped_count=skipped_count,
        success_rate=success_rate,
        emails_sent_count=emails_sent_count,
    )
