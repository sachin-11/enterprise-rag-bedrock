import asyncio
import logging
from collections.abc import Callable
from contextvars import Token
from contextlib import asynccontextmanager, suppress

import anyio.to_thread
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import FastAPI, Request
from fastapi.concurrency import run_in_threadpool
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from langsmith.utils import LangSmithError
from sqlalchemy.exc import SQLAlchemyError

from app.api.admin import router as admin_router
from app.api.auth import router as auth_router
from app.api.chat import router as chat_router
from app.api.channels import router as channels_router
from app.api.conversations import router as conversations_router
from app.api.documents import router as documents_router
from app.api.drive import router as drive_router
from app.api.groups import router as groups_router
from app.api.health import router as health_router
from app.api.mcp import router as mcp_router
from app.api.eval_cases import router as eval_cases_router
from app.api.tickets import router as tickets_router
from app.core import timing
from app.core.config import settings
from app.core.llm import check_fallback_settings
from app.core.request_context import (
    CORRELATION_ID_HEADER,
    bind_correlation_id,
    normalize_correlation_id,
    reset_correlation_id,
)
from app.middleware.rate_limit import RateLimitMiddleware
from app.services import admin_refresh_service, drive_sync_service, google_drive

logger = logging.getLogger(__name__)


async def _every_minute(action: Callable[[], None], name: str) -> None:
    """For jobs that check by themselves what is due. Each server runs them; the database lets one do the work."""
    while True:
        await asyncio.sleep(60)
        try:
            await run_in_threadpool(action)
        except Exception:
            logger.exception("%s failed", name)


@asynccontextmanager
async def _lifespan(app: FastAPI):
    # Not a hard failure — this deployment may be a local/dev environment
    # where provisioning a Bedrock Guardrail isn't worth the setup cost. But
    # guardrail_service.check_content() silently no-ops without it (see its
    # docstring), so a production deploy that forgot to set this would run
    # with the INPUT/OUTPUT guardrail checks quietly doing nothing — loud at
    # startup, not silent, is the point here.
    timing.configure()
    check_fallback_settings()
    # The default of 40 made questions wait in line from about 50 users asking at once.
    anyio.to_thread.current_default_thread_limiter().total_tokens = settings.worker_threads
    if settings.guardrail_required and not settings.bedrock_guardrail_id:
        raise RuntimeError("GUARDRAIL_REQUIRED is true but BEDROCK_GUARDRAIL_ID is not set.")
    if not settings.bedrock_guardrail_id:
        logger.warning(
            "BEDROCK_GUARDRAIL_ID is not set — chat requests will run without "
            "AWS Bedrock Guardrail content screening (guardrail_service.check_content "
            "no-ops). Set BEDROCK_GUARDRAIL_ID before deploying to production."
        )
    if not settings.rate_limit_enabled:
        logger.warning(
            "RATE_LIMIT_ENABLED is false — distributed API rate limiting is disabled. "
            "Enable it and configure REDIS_URL before production deployment."
        )
    if drive_sync_service.is_enabled():
        google_drive.account_email()  # a broken key should stop the deploy, not every sync
    jobs = []
    if drive_sync_service.is_enabled():
        jobs.append(asyncio.create_task(_every_minute(drive_sync_service.sync_due_folders, "Drive sync")))
    if settings.run_history_enabled:
        jobs.append(asyncio.create_task(_every_minute(admin_refresh_service.refresh, "Admin data refresh")))
    yield
    for job in jobs:
        job.cancel()
        with suppress(asyncio.CancelledError):
            await job


app = FastAPI(title="Enterprise RAG Bedrock API", lifespan=_lifespan)


@app.middleware("http")
async def correlation_context(request, call_next):
    correlation_id = normalize_correlation_id(request.headers.get(CORRELATION_ID_HEADER))
    request.state.correlation_id = correlation_id
    token: Token = bind_correlation_id(correlation_id)
    try:
        response = await call_next(request)
        response.headers[CORRELATION_ID_HEADER] = correlation_id
        return response
    finally:
        reset_correlation_id(token)

# Before CORS, which then wraps it: without CORS headers a browser can't read the 429's message.
app.add_middleware(RateLimitMiddleware)

# allow_credentials is required for the session cookies set by /auth/* to be
# sent back on cross-origin requests — note this only works with an explicit
# allow_origins list, never "*" (browsers reject wildcard + credentials).
# The allow-list itself comes from settings.cors_allowed_origins (env-driven,
# see app/core/config.py) so a deployed frontend's real origin can be added
# without touching this file.
app.add_middleware(
    CORSMiddleware,
    allow_origins=settings.cors_allowed_origins,
    allow_credentials=True,
    allow_methods=["*"],
    allow_headers=["*"],
)


@app.exception_handler(LangSmithError)
@app.exception_handler(ClientError)
@app.exception_handler(BotoCoreError)
@app.exception_handler(SQLAlchemyError)
async def service_unavailable(request: Request, exc: Exception) -> JSONResponse:
    """An AWS, LangSmith or database failure that no endpoint handled.

    Left alone it would skip the CORS middleware, and the browser would report
    a network error instead of this message.
    """
    logger.error("Unhandled service error in %s %s", request.method, request.url.path, exc_info=exc)
    return JSONResponse(status_code=502, content={"detail": "This couldn't be loaded right now. Please try again."})


app.include_router(health_router)
app.include_router(auth_router)
app.include_router(documents_router)
app.include_router(chat_router)
app.include_router(channels_router)
app.include_router(conversations_router)
app.include_router(admin_router)
app.include_router(eval_cases_router)
app.include_router(drive_router)
app.include_router(groups_router)
app.include_router(tickets_router)
app.include_router(mcp_router)
