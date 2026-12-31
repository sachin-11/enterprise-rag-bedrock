"""Logs how long each LangSmith request and database query takes, when LOG_TIMINGS is true.

Only paths, sizes and durations are logged, never questions, answers or query values.
"""

from __future__ import annotations

import logging
import time
from urllib.parse import urlsplit

import requests
from sqlalchemy import event
from sqlalchemy.engine import Engine

from app.core.config import settings

logger = logging.getLogger("app.timing")


def configure() -> None:
    """uvicorn leaves the app's own loggers at WARNING, which would drop these lines."""
    if settings.log_timings and not logger.handlers:
        handler = logging.StreamHandler()
        handler.setFormatter(logging.Formatter("%(levelname)s: %(name)s %(message)s"))
        logger.addHandler(handler)
        logger.setLevel(logging.INFO)


class TimedSession(requests.Session):
    """For langsmith.Client(session=...): one line per HTTP request, so one per page of results."""

    def request(self, method, url, **kwargs):
        started = time.perf_counter()
        response = None
        try:
            response = super().request(method, url, **kwargs)
            return response
        finally:
            if logger.isEnabledFor(logging.INFO):
                # The SDK's adapter waits and retries by itself on 429 and 5xx, which otherwise looks like one slow call.
                history = getattr(getattr(response, "raw", None), "retries", None)
                retried = [attempt.status for attempt in history.history] if history else []
                logger.info(
                    "langsmith %s %s %.0fms status=%s bytes=%s retried=%s",
                    method,
                    urlsplit(url).path,
                    (time.perf_counter() - started) * 1000,
                    response.status_code if response is not None else "failed",
                    len(response.content) if response is not None else 0,
                    retried,
                )


def time_queries(engine: Engine) -> None:
    if not settings.log_timings:
        return

    @event.listens_for(engine, "before_cursor_execute")
    def _start(conn, cursor, statement, parameters, context, executemany):
        context.started_at = time.perf_counter()

    @event.listens_for(engine, "after_cursor_execute")
    def _finish(conn, cursor, statement, parameters, context, executemany):
        elapsed_ms = (time.perf_counter() - context.started_at) * 1000
        logger.info("db %.1fms %s", elapsed_ms, " ".join(statement.split())[:120])
