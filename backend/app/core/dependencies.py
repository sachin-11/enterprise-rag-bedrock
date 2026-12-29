from fastapi import Depends, HTTPException, Request, status
from fastapi.concurrency import run_in_threadpool

from app.core.config import settings
from app.core.request_context import build_web_request_context
from app.middleware.rate_limit import client_ip
from app.models.context import RequestContext
from app.models.user import CurrentUser
from app.services import budget_service, demo_service
from app.services.auth_service import AuthError, NoOrganizationError, verify_id_token
from app.services.rate_limit_service import RateLimitBackendError, RateLimitScope, get_rate_limit_service

ID_TOKEN_COOKIE = "id_token"
REFRESH_TOKEN_COOKIE = "refresh_token"
# Cognito's real Username is the `sub` UUID, not the email — email is only a
# login *alias*. AdminInitiateAuth's REFRESH_TOKEN_AUTH flow verifies
# SECRET_HASH against the real Username, so this cookie must hold the sub,
# not the email, or refresh fails with "Unable to verify secret hash".
USERNAME_COOKIE = "cognito_username"
DEMO_COOKIE = "demo_session"


def _get_demo_visitor(request: Request) -> CurrentUser | None:
    """The demo visitor behind this request. A real session, even one that needs a refresh, comes first."""
    token = request.cookies.get(DEMO_COOKIE)
    if not settings.demo_enabled or not token or request.cookies.get(REFRESH_TOKEN_COOKIE):
        return None
    try:
        return demo_service.get_visitor(token)
    except demo_service.DemoUnavailableError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The demo is unavailable right now. Please try again."
        ) from exc


def get_current_user(request: Request) -> CurrentUser:
    """Verify the session cookie and resolve it to a user + their org (tenant).

    This is the sole source of tenant_id for every tenant-scoped endpoint —
    replaces the old client-supplied, unverified X-Tenant-ID header. A
    request can no longer claim to belong to a tenant; it must prove it via
    a Cognito-signed token.
    """
    token = request.cookies.get(ID_TOKEN_COOKIE)
    if not token:
        visitor = _get_demo_visitor(request)
        if visitor is not None:
            return visitor
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail="Not authenticated")

    try:
        claims = verify_id_token(token)
    except NoOrganizationError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except AuthError as exc:
        raise HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=str(exc)) from exc

    return CurrentUser(user_id=claims.user_id, email=claims.email, tenant_id=claims.tenant_id, is_admin=claims.is_admin)


def require_admin(current_user: CurrentUser = Depends(get_current_user)) -> CurrentUser:
    """Gate for org-admin-only endpoints — see app/api/admin.py.

    Scoped to the requester's own tenant_id implicitly: current_user.tenant_id
    is what every admin_service call filters by, so this never grants
    visibility into another organization.
    """
    if not current_user.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required.")
    return current_user


def enforce_rate_limit(context: RequestContext) -> None:
    if settings.rate_limit_enabled:
        try:
            decision = get_rate_limit_service().check(
                [
                    RateLimitScope("tenant", context.tenant_id, settings.tenant_requests_per_window),
                    RateLimitScope(
                        "tenant-user",
                        f"{context.tenant_id}:{context.user_id}",
                        settings.user_requests_per_window,
                    ),
                ]
            )
        except RateLimitBackendError as exc:
            raise HTTPException(
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
                detail="Request protection is temporarily unavailable.",
            ) from exc
        if not decision.allowed:
            raise HTTPException(
                status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                detail="Request rate limit exceeded.",
                headers={"Retry-After": str(decision.retry_after_seconds)},
            )


def get_request_context(
    request: Request,
    current_user: CurrentUser = Depends(get_current_user),
) -> RequestContext:
    """Return the channel-neutral context derived from verified identity."""

    context = build_web_request_context(request, current_user)
    enforce_rate_limit(context)
    return context


async def _apply_budget(context: RequestContext) -> RequestContext:
    # Only effective from an async dependency: a value bound in a sync one
    # stays in its worker thread and never reaches the endpoint.
    budget_service.bind_tenant(context.tenant_id)
    budget = await run_in_threadpool(budget_service.get_status, context.tenant_id)
    if budget.is_exhausted:
        owner = "The demo" if context.is_demo else "Your organization"
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail=(
                f"{owner} has used its AI budget for this month. "
                f"It resets on {budget.resets_on.day} {budget.resets_on:%B}."
            ),
        )
    return context


def _enforce_demo_limits(context: RequestContext, ip: str) -> None:
    try:
        decision = demo_service.check_question_limits(context.user_id, ip)
    except RateLimitBackendError as exc:
        raise HTTPException(
            status.HTTP_503_SERVICE_UNAVAILABLE, "The demo is unavailable right now. Please try again."
        ) from exc
    if not decision.allowed:
        raise HTTPException(
            status.HTTP_429_TOO_MANY_REQUESTS,
            "The demo's question limit for today is reached. Sign up to use your own documents, or come back tomorrow.",
            headers={"Retry-After": str(decision.retry_after_seconds)},
        )


async def get_llm_context(
    request: Request, context: RequestContext = Depends(get_request_context)
) -> RequestContext:
    """For endpoints that call a chat model: enforces the budget and charges the organization."""
    await _apply_budget(context)
    if context.is_demo:
        await run_in_threadpool(_enforce_demo_limits, context, client_ip(request))
    return context


def require_admin_context(context: RequestContext = Depends(get_request_context)) -> RequestContext:
    if not context.is_admin:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Admin access required.")
    return context


async def require_admin_llm_context(context: RequestContext = Depends(require_admin_context)) -> RequestContext:
    return await _apply_budget(context)
