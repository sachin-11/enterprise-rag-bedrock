"""Keeps a small copy of LangSmith run data in Postgres, for the admin page.

LangSmith allows only a few run queries per 10 seconds and returns 100 runs per
page, so reading it on every page load took up to 20 seconds. One server copies
what is new every few minutes, for all organizations at once.

Off unless RUN_HISTORY_ENABLED is true; the admin page then reads LangSmith
through admin_cache instead.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable, Iterator
from datetime import datetime, timedelta, timezone
from functools import lru_cache
from itertools import islice

from langsmith import Client
from langsmith.schemas import Run
from sqlalchemy import delete, or_, select, update
from sqlalchemy.exc import IntegrityError, SQLAlchemyError

from app.core.config import settings
from app.core.timing import TimedSession
from app.db.models.run_history import RunHistorySync, RunRecord
from app.db.session import get_session_factory
from app.services.pii_service import redact_pii

logger = logging.getLogger(__name__)

PIPELINE_RUN_NAME = "chat_query_pipeline"
RATING_KEY = "user_score"  # 👍/👎, see feedback_service
RUN_FIELDS = ["id", "start_time", "end_time", "total_cost", "status", "extra", "inputs", "feedback_stats"]
LANGSMITH_PAGE_SIZE = 100

HISTORY = timedelta(days=90)
SYNC_INTERVAL = timedelta(minutes=5)
# Runs this recent are read again: they may have been unfinished, or their cost not yet known.
RUN_OVERLAP = timedelta(hours=1)
FEEDBACK_OVERLAP = timedelta(minutes=10)
# A sync refreshes its claim after every page, so one this old belongs to a server that stopped.
ABANDONED_AFTER = timedelta(minutes=10)
_SYNC_ID = 1


@lru_cache
def _langsmith_client() -> Client:
    # Nobody waits for this one, so it keeps the SDK's patient retries.
    return Client(api_key=settings.langsmith_api_key, session=TimedSession(), timeout_ms=(5_000, 30_000))


@lru_cache
def _project_id() -> str:
    return str(_langsmith_client().read_project(project_name=settings.langsmith_project).id)


def _now() -> datetime:
    return datetime.now(timezone.utc)


def to_record(run: Run) -> RunRecord:
    """`run` must have been read with RUN_FIELDS."""
    metadata = (run.extra or {}).get("metadata") or {}
    # Older runs and cache hits have only source_count. Blocked questions have neither, and aren't gaps.
    is_gap = metadata.get("strong_source_count", metadata.get("source_count")) == 0
    question = ((run.inputs or {}).get("query") or "").strip() if is_gap else ""
    ratings = (run.feedback_stats or {}).get(RATING_KEY) or {}
    rating_count = ratings.get("n") or 0
    return RunRecord(
        run_id=str(run.id),
        tenant_id=metadata.get("tenant_id"),
        user_id=metadata.get("user_id"),
        start_time=run.start_time,
        end_time=run.end_time,
        is_error=run.status == "error",
        total_cost=float(run.total_cost or 0),
        cache_hit=metadata.get("cache_hit"),
        gap_question=question.replace("\x00", "") or None,  # Postgres rejects NUL in text
        rating_count=rating_count,
        positive_count=round(rating_count * (ratings.get("avg") or 0)),
    )


def read(tenant_id: str, since: datetime, limit: int) -> list[RunRecord] | None:
    """The organization's runs, newest first. None if the copy doesn't go back that far or can't be read."""
    if not settings.run_history_enabled:
        return None
    try:
        with get_session_factory()() as db:
            is_covered = select(RunHistorySync.id).where(
                RunHistorySync.synced_through.is_not(None), RunHistorySync.covered_from <= since
            )
            if db.scalar(is_covered) is None:
                return None
            return list(
                db.scalars(
                    select(RunRecord)
                    .where(RunRecord.tenant_id == tenant_id, RunRecord.start_time >= since)
                    .order_by(RunRecord.start_time.desc())
                    .limit(limit)
                )
            )
    except SQLAlchemyError:
        logger.exception("Run history can't be read (tenant=%s)", tenant_id)
        return None


def add_rating(tenant_id: str, run_id: str, is_positive: bool) -> None:
    """Shows a new rating at once. The next sync replaces the counts with LangSmith's. Never raises."""
    if not settings.run_history_enabled:
        return
    try:
        with get_session_factory().begin() as db:
            db.execute(
                update(RunRecord)
                .where(RunRecord.run_id == run_id, RunRecord.tenant_id == tenant_id)
                .values(
                    rating_count=RunRecord.rating_count + 1,
                    positive_count=RunRecord.positive_count + int(is_positive),
                )
            )
    except SQLAlchemyError:
        logger.exception("A rating wasn't added to the run history (tenant=%s run=%s)", tenant_id, run_id)


def active_tenants(days: int = 30) -> list[str]:
    with get_session_factory()() as db:
        query = select(RunRecord.tenant_id).where(RunRecord.start_time >= _now() - timedelta(days=days))
        return list(db.scalars(query.distinct().order_by(RunRecord.tenant_id)))


def sync(feedback_keys: list[str]) -> set[str] | None:
    """Copies what is new. Returns the organizations with new feedback, or None if a sync isn't due.

    Safe to call on several servers at once.
    """
    now = _now()
    claimed, synced_through = _claim(now)
    if not claimed:
        return None
    try:
        since = synced_through - RUN_OVERLAP if synced_through else now - HISTORY
        runs = _langsmith_client().list_runs(
            project_id=_project_id(), filter=f'eq(name, "{PIPELINE_RUN_NAME}")', start_time=since, select=RUN_FIELDS
        )
        _save(runs)
        changed = _sync_feedback((synced_through or now) - FEEDBACK_OVERLAP, feedback_keys)
        with get_session_factory().begin() as db:
            db.execute(delete(RunRecord).where(RunRecord.start_time < now - HISTORY))
            db.execute(
                update(RunHistorySync).values(started_at=None, synced_through=now, covered_from=now - HISTORY)
            )
        return changed
    except BaseException:
        with get_session_factory().begin() as db:
            db.execute(update(RunHistorySync).values(started_at=None))
        raise


def _claim(now: datetime) -> tuple[bool, datetime | None]:
    """(whether this server should sync now, when the last sync was)."""
    try:
        with get_session_factory().begin() as db:
            if db.get(RunHistorySync, _SYNC_ID) is None:
                db.add(RunHistorySync(id=_SYNC_ID))
    except IntegrityError:
        pass  # another server has just added it
    with get_session_factory().begin() as db:
        claimed = db.execute(
            update(RunHistorySync)
            .where(
                or_(RunHistorySync.started_at.is_(None), RunHistorySync.started_at < now - ABANDONED_AFTER),
                or_(RunHistorySync.synced_through.is_(None), RunHistorySync.synced_through < now - SYNC_INTERVAL),
            )
            .values(started_at=now),
            execution_options={"synchronize_session": False},
        )
        synced_through = db.scalar(select(RunHistorySync.synced_through))
    if synced_through and synced_through.tzinfo is None:  # SQLite, in tests
        synced_through = synced_through.replace(tzinfo=timezone.utc)
    return claimed.rowcount == 1, synced_through


def _pages(items: Iterable) -> Iterator[list]:
    iterator = iter(items)
    while page := list(islice(iterator, LANGSMITH_PAGE_SIZE)):
        yield page


def _save(runs: Iterable[Run]) -> None:
    for page in _pages(runs):
        records = [record for record in map(to_record, page) if record.tenant_id]
        for record in records:
            if record.gap_question:
                record.gap_question = redact_pii(record.gap_question).text
        with get_session_factory().begin() as db:
            # Loads them together; merge would otherwise query one by one.
            _existing = db.scalars(select(RunRecord).where(RunRecord.run_id.in_([r.run_id for r in records]))).all()
            for record in records:
                db.merge(record)
            db.execute(update(RunHistorySync).values(started_at=_now()))


def _sync_feedback(since: datetime, feedback_keys: list[str]) -> set[str]:
    """A run can be rated long after it was copied, so new feedback is looked up separately."""
    client = _langsmith_client()
    feedback = list(
        client.list_feedback(feedback_key=feedback_keys, session=_project_id(), min_created_at=since.isoformat())
    )
    rated = sorted({str(entry.run_id) for entry in feedback if entry.key == RATING_KEY})
    for ids in _pages(rated):
        _save(client.list_runs(project_id=_project_id(), id=ids, select=RUN_FIELDS, limit=len(ids)))
    changed: set[str] = set()
    with get_session_factory()() as db:
        for ids in _pages(sorted({str(entry.run_id) for entry in feedback})):
            changed.update(db.scalars(select(RunRecord.tenant_id).where(RunRecord.run_id.in_(ids)).distinct()))
    return changed
