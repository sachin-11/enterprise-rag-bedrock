"""The public demo: anyone can ask questions about a few sample documents.

A visitor gets a random session token instead of an account. Every visitor is a
separate member of one reserved organization, so they never see each other's
chats, and the usual access rules apply to them. Sessions and limits live in
Redis; without Redis the demo is unavailable rather than unlimited.
"""

from __future__ import annotations

import hashlib
import logging
import secrets
import uuid

from redis.exceptions import RedisError

from app.core.config import settings
from app.core.redis import get_redis_client
from app.models.context import DEMO_TENANT_ID
from app.models.user import CurrentUser
from app.services.rate_limit_service import RateLimitDecision, RateLimitScope, RateLimitService

logger = logging.getLogger(__name__)

SESSION_SECONDS = 4 * 3600
MAX_QUESTION_LENGTH = 500
# Sample documents are shared with this ID, which every visitor has.
VISITORS_ACCESS_ID = "demo-visitors"

_DAY_SECONDS = 24 * 3600


class DemoUnavailableError(Exception):
    """The session store can't be reached."""


def _key(token: str) -> str:
    # Only the hash is stored: reading Redis doesn't give anyone a usable session.
    return f"demo-session:{hashlib.sha256(token.encode('utf-8')).hexdigest()}"


def start_session() -> str:
    token = secrets.token_urlsafe(32)
    try:
        get_redis_client().set(_key(token), str(uuid.uuid4()), ex=SESSION_SECONDS)
    except RedisError as exc:
        logger.exception("A demo session couldn't be started")
        raise DemoUnavailableError from exc
    return token


def get_visitor(token: str) -> CurrentUser | None:
    """None when the session has ended or never existed."""
    try:
        visitor_id = get_redis_client().get(_key(token))
    except RedisError as exc:
        logger.exception("A demo session couldn't be checked")
        raise DemoUnavailableError from exc
    if visitor_id is None:
        return None
    return CurrentUser(user_id=visitor_id, email="visitor@example.com", tenant_id=DEMO_TENANT_ID)


def end_session(token: str) -> None:
    try:
        get_redis_client().delete(_key(token))
    except RedisError:
        logger.warning("A demo session couldn't be deleted; it ends by itself", exc_info=True)


def check_question_limits(visitor_id: str, ip: str) -> RateLimitDecision:
    """Counts one question. Raises RateLimitBackendError when it can't be counted."""
    limits = RateLimitService(get_redis_client(), _DAY_SECONDS)
    decision = limits.check(
        [
            RateLimitScope("demo-visitor", visitor_id, settings.demo_questions_per_visitor),
            # Starting a new session doesn't give more than this.
            RateLimitScope("demo-ip", ip, settings.demo_questions_per_ip),
        ]
    )
    if not decision.allowed:
        return decision
    # Checked separately: a visitor who keeps asking after their own limit must not use up everyone's.
    return limits.check([RateLimitScope("demo-total", DEMO_TENANT_ID, settings.demo_questions_per_day)])
