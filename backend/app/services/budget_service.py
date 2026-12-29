"""Monthly LLM token budget per organization, counted in Redis.

Every chat model reports its tokens to record_tokens (see core/llm.py), which
charges the organization bound to the current request. The check runs before a
request starts, so questions already in progress can end slightly over budget.

Redis being down never blocks a question: a short outage costs a few uncounted
tokens, while blocking would take chat down for every customer.
"""

from __future__ import annotations

import hashlib
import logging
from contextvars import ContextVar
from dataclasses import dataclass
from datetime import date, datetime, timezone

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import get_redis_client
from app.models.context import DEMO_TENANT_ID

logger = logging.getLogger(__name__)

# Longer than any month, so a counter outlives its month and then disappears.
_KEY_LIFETIME_SECONDS = 40 * 24 * 3600

_tenant_id: ContextVar[str | None] = ContextVar("llm_budget_tenant", default=None)


@dataclass(frozen=True)
class BudgetStatus:
    limit: int  # 0 means no budget is set
    used: int | None  # None when it couldn't be read
    resets_on: date

    @property
    def is_exhausted(self) -> bool:
        return self.limit > 0 and self.used is not None and self.used >= self.limit


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _key(tenant_id: str, day: date) -> str:
    tenant_hash = hashlib.sha256(tenant_id.encode("utf-8")).hexdigest()[:32]
    return f"llm-tokens:{tenant_hash}:{day:%Y-%m}"


def _limit(tenant_id: str) -> int:
    if tenant_id == DEMO_TENANT_ID:
        return settings.demo_monthly_token_budget
    return settings.tenant_monthly_token_budget


def bind_tenant(tenant_id: str) -> None:
    """Charges the model calls of the current request, and its background work, to this organization."""
    _tenant_id.set(tenant_id)


def record_tokens(tokens: int) -> None:
    """Never raises: the answer has been paid for already and must reach the user."""
    tenant_id = _tenant_id.get()
    if tenant_id is None or tokens <= 0 or _limit(tenant_id) <= 0:
        return
    key = _key(tenant_id, _today())
    try:
        pipeline = get_redis_client().pipeline()
        pipeline.incrby(key, tokens)
        pipeline.expire(key, _KEY_LIFETIME_SECONDS)
        pipeline.execute()
    except RedisError as exc:
        logger.warning("%d LLM tokens were not counted (tenant=%s): %s", tokens, tenant_id, exc)


def get_status(tenant_id: str) -> BudgetStatus:
    today = _today()
    resets_on = date(today.year + today.month // 12, today.month % 12 + 1, 1)
    limit = _limit(tenant_id)
    if limit <= 0:
        return BudgetStatus(limit=0, used=None, resets_on=resets_on)
    try:
        used = int(get_redis_client().get(_key(tenant_id, today)) or 0)
    except RedisError as exc:
        logger.warning("The LLM budget couldn't be read, so it isn't enforced (tenant=%s): %s", tenant_id, exc)
        used = None
    return BudgetStatus(limit=limit, used=used, resets_on=resets_on)
