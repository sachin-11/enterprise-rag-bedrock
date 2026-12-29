"""Personal tokens that let an AI tool search as the user who created them."""

from __future__ import annotations

import hashlib
import secrets
import uuid
from datetime import datetime, timedelta, timezone

from sqlalchemy import delete, func, or_, select, update

from app.db.models.api_token import ApiToken
from app.db.session import get_session_factory
from app.models.api_token import CreatedToken, TokenView
from app.models.context import RequestContext
from app.models.user import CurrentUser
from app.services import audit_service, auth_service

TOKEN_PREFIX = "rag_"  # lets secret scanners and people recognise a leaked token
TOKEN_LIFETIME = timedelta(days=90)
MAX_TOKENS_PER_USER = 10
_LAST_USED_PRECISION = timedelta(minutes=1)


class TokenNotFoundError(Exception):
    """No such token for this user."""


class TooManyTokensError(Exception):
    """The user must delete a token before creating another."""


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _hash(token: str) -> str:
    # A plain hash is enough: the token is 256 random bits, not a guessable password.
    return hashlib.sha256(token.encode()).hexdigest()


def _utc(value: datetime | None) -> datetime | None:
    if value is not None and value.tzinfo is None:  # SQLite, used in tests, drops the time zone
        return value.replace(tzinfo=timezone.utc)
    return value


def _view(row: ApiToken) -> TokenView:
    return TokenView(
        token_id=row.token_id,
        name=row.name,
        created_at=_utc(row.created_at),
        expires_at=_utc(row.expires_at),
        last_used_at=_utc(row.last_used_at),
    )


def _own(context: RequestContext) -> tuple:
    return ApiToken.tenant_id == context.tenant_id, ApiToken.user_id == context.user_id


def list_tokens(context: RequestContext) -> list[TokenView]:
    query = select(ApiToken).where(*_own(context)).order_by(ApiToken.created_at.desc())
    with get_session_factory()() as db:
        return [_view(row) for row in db.scalars(query)]


def create_token(context: RequestContext, name: str) -> CreatedToken:
    token = TOKEN_PREFIX + secrets.token_urlsafe(32)
    now = _now()
    row = ApiToken(
        token_id=uuid.uuid4().hex,
        tenant_id=context.tenant_id,
        user_id=context.user_id,
        name=name,
        token_hash=_hash(token),
        created_at=now,
        expires_at=now + TOKEN_LIFETIME,
    )
    with get_session_factory().begin() as db:
        # Expired tokens only take up places.
        db.execute(delete(ApiToken).where(*_own(context), ApiToken.expires_at <= now))
        if db.scalar(select(func.count()).select_from(ApiToken).where(*_own(context))) >= MAX_TOKENS_PER_USER:
            raise TooManyTokensError
        db.add(row)
    _audit(context, audit_service.ACTION_API_TOKEN_CREATED, name)
    return CreatedToken(**_view(row).model_dump(), token=token)


def delete_token(context: RequestContext, token_id: str) -> None:
    with get_session_factory().begin() as db:
        row = db.scalar(select(ApiToken).where(*_own(context), ApiToken.token_id == token_id))
        if row is None:
            raise TokenNotFoundError
        name = row.name
        db.delete(row)
    _audit(context, audit_service.ACTION_API_TOKEN_DELETED, name)


def authenticate(token: str) -> CurrentUser | None:
    """The user a token belongs to, or None if it doesn't give access (any more).

    Raises AuthError when Cognito can't be asked, which must not count as access.
    """
    now = _now()
    with get_session_factory().begin() as db:
        row = db.scalar(select(ApiToken).where(ApiToken.token_hash == _hash(token), ApiToken.expires_at > now))
        if row is None:
            return None
        token_id, tenant_id, user_id = row.token_id, row.tenant_id, row.user_id

    # Read now, not when the token was created: the user may have been suspended,
    # removed or given another role since.
    member = next((m for m in auth_service.list_org_members(tenant_id) if m.user_id == user_id), None)
    if member is None or not member.enabled:
        return None

    is_stale = or_(ApiToken.last_used_at.is_(None), ApiToken.last_used_at < now - _LAST_USED_PRECISION)
    with get_session_factory().begin() as db:
        db.execute(
            update(ApiToken)
            .where(ApiToken.token_id == token_id, is_stale)
            .values(last_used_at=now)
            .execution_options(synchronize_session=False)
        )
    return CurrentUser(user_id=user_id, email=member.email, tenant_id=tenant_id, is_admin=member.is_admin)


def _audit(context: RequestContext, action: str, name: str) -> None:
    audit_service.log_event(
        context.tenant_id,
        context.user_id,
        str(context.email),
        action,
        target=name,
        correlation_id=context.correlation_id,
    )
