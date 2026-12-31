"""The copy of LangSmith run data in the database, and the admin numbers read from it."""

import os
import re
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from alembic import command
from alembic.config import Config
from sqlalchemy import create_engine, func, inspect, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.db.base import Base
from app.db.models import RunHistorySync, RunRecord
from app.services import admin_cache, admin_refresh_service, admin_service, run_history_service as history

NOW = datetime.now(timezone.utc)
KEYS = ["user_score", "online_grounded"]


class FakeLangSmith:
    def __init__(self):
        self.runs = []
        self.feedback = []
        self.queries = []
        self.error = None

    def add(self, tenant_id="tenant-a", days_ago=0.0, cost=0.01, seconds=1, status="success", query="q?", **metadata):
        start = NOW - timedelta(days=days_ago)
        run = SimpleNamespace(
            id=uuid.uuid4(), start_time=start, end_time=start + timedelta(seconds=seconds), total_cost=cost,
            status=status, inputs={"query": query}, feedback_stats=None,
            extra={"metadata": {"tenant_id": tenant_id, "user_id": "bob", **metadata}},
        )
        self.runs.append(run)
        return run

    def rate(self, run, *scores):
        run.feedback_stats = {"user_score": {"n": len(scores), "avg": sum(scores) / len(scores)}}
        self.feedback.append(SimpleNamespace(run_id=run.id, key="user_score", created_at=datetime.now(timezone.utc)))

    def list_runs(self, id=None, start_time=None, filter="", **kwargs):
        self.queries.append(kwargs | {"id": id, "start_time": start_time})
        if self.error:
            raise self.error
        for run in self.runs:
            tenant = run.extra["metadata"]["tenant_id"]
            if id is not None and str(run.id) not in id:
                continue
            if start_time is not None and run.start_time < start_time:
                continue
            before = re.search(r'lt\(start_time, "([^"]+)"\)', filter)
            if before and run.start_time >= datetime.fromisoformat(before[1]):
                continue
            if "tenant_id" in filter and f'"{tenant}"' not in filter:
                continue
            yield run

    def list_feedback(self, feedback_key, session, min_created_at):
        since = datetime.fromisoformat(min_created_at)
        return [f for f in self.feedback if f.key in feedback_key and f.created_at >= since]


@pytest.fixture
def langsmith(monkeypatch):
    fake = FakeLangSmith()
    monkeypatch.setattr(history, "_langsmith_client", lambda: fake)
    monkeypatch.setattr(admin_service, "_langsmith_client", lambda: fake)
    return fake


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'history.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(history, "get_session_factory", lambda: factory)
    monkeypatch.setattr(settings, "run_history_enabled", True)
    yield factory
    engine.dispose()


def _make_due(sessions):
    with sessions.begin() as db:
        state = db.get(RunHistorySync, 1)
        state.synced_through -= timedelta(minutes=6)


def test_the_copy_gives_the_same_numbers_as_langsmith(sessions, langsmith, monkeypatch):
    langsmith.add(cost=0.02, seconds=3, cache_hit=False, strong_source_count=2)
    langsmith.add(cost=0, seconds=1, cache_hit=True, source_count=0, query="Parking?")
    langsmith.add(status="error", query="parking? ", strong_source_count=0)
    langsmith.rate(langsmith.add(), 1, 0, 1)
    langsmith.add(tenant_id="tenant-b", cost=99)
    langsmith.add(days_ago=20, cost=5)

    def numbers():
        gaps = [(gap.query, gap.occurrence_count) for gap in admin_service.get_knowledge_gaps("tenant-a")]
        return admin_service.get_org_stats("tenant-a", 7), gaps, admin_service.get_user_breakdown("tenant-a", 7)

    direct = numbers()  # nothing is copied yet, so this reads LangSmith
    assert history.sync(KEYS) == {"tenant-a"}
    langsmith.queries.clear()
    copied = numbers()
    assert langsmith.queries == []

    stats, gaps, users = copied
    assert stats == direct[0]
    assert (stats.query_count, stats.error_count, stats.feedback_count, stats.cache_hit_rate) == (4, 1, 3, 0.5)
    assert stats.feedback_positive_rate == pytest.approx(2 / 3)
    assert [(q.lower(), n) for q, n in gaps] == [(q.lower(), n) for q, n in direct[1]] == [("parking?", 2)]
    assert users["bob"].query_count == 4


def test_only_new_runs_and_ratings_are_copied(sessions, langsmith):
    old = langsmith.add(days_ago=3)
    assert history.sync(KEYS) == set()
    assert history.sync(KEYS) is None  # not due yet

    _make_due(sessions)
    langsmith.queries.clear()
    langsmith.rate(old, 0)
    langsmith.add(tenant_id="tenant-b")
    assert history.sync(KEYS) == {"tenant-a"}
    assert langsmith.queries[0]["start_time"] > NOW - timedelta(hours=2)
    assert langsmith.queries[1]["id"] == [str(old.id)]
    assert admin_service.get_org_stats("tenant-a").feedback_count == 1
    assert admin_service.get_org_stats("tenant-b").query_count == 1


def test_a_rating_shows_before_the_next_sync_and_only_for_its_organization(sessions, langsmith):
    run = langsmith.add()
    history.sync(KEYS)
    history.add_rating("tenant-b", str(run.id), True)
    assert admin_service.get_org_stats("tenant-a").feedback_count == 0
    history.add_rating("tenant-a", str(run.id), True)
    stats = admin_service.get_org_stats("tenant-a")
    assert (stats.feedback_count, stats.feedback_positive_rate) == (1, 1.0)


def test_stores_only_questions_without_an_answer_and_no_secrets(sessions, langsmith):
    langsmith.add(query="Answered?", strong_source_count=1)
    langsmith.add(query="Why is password: hunter2hunter2 wrong?", strong_source_count=0)
    history.sync(KEYS)
    with sessions() as db:
        [question] = [q for q in db.scalars(select(RunRecord.gap_question)) if q]
    assert "hunter2" not in question and "REDACTED" in question


def test_a_failed_sync_is_tried_again_and_old_numbers_stay(sessions, langsmith):
    langsmith.add()
    history.sync(KEYS)
    _make_due(sessions)
    langsmith.error = RuntimeError("down")
    with pytest.raises(RuntimeError):
        history.sync(KEYS)
    assert admin_service.get_org_stats("tenant-a").query_count == 1
    langsmith.error = None
    assert history.sync(KEYS) is not None


def test_periods_the_copy_does_not_cover_are_read_from_langsmith(sessions, langsmith):
    langsmith.add(days_ago=100)
    history.sync(KEYS)
    assert admin_service.get_org_stats("tenant-a", 90).query_count == 0
    assert admin_service.get_org_stats("tenant-a", 120).query_count == 1


def test_a_database_outage_falls_back_to_langsmith(langsmith, monkeypatch):
    def broken():
        raise OperationalError("select", {}, Exception("down"))

    monkeypatch.setattr(settings, "run_history_enabled", True)
    monkeypatch.setattr(history, "get_session_factory", broken)
    langsmith.add()
    assert admin_service.get_org_stats("tenant-a").query_count == 1


def test_panels_share_one_download_and_add_only_older_runs(langsmith, monkeypatch):
    for days_ago in (1, 10, 40):
        langsmith.add(days_ago=days_ago, strong_source_count=0, query=f"{days_ago}?")
    langsmith.add(tenant_id="tenant-b", strong_source_count=0, query="b?")

    assert admin_service.get_org_stats("tenant-a", 7).query_count == 1
    assert {gap.query for gap in admin_service.get_knowledge_gaps("tenant-a", 30)} == {"1?", "10?"}
    assert sum(p.query_count for p in admin_service.get_feedback_trend("tenant-a", 8)) == 3
    assert len(langsmith.queries) == 3
    assert admin_service.get_user_breakdown("tenant-a", 7)["bob"].query_count == 1
    assert len(langsmith.queries) == 3  # the wider download already had them
    assert [gap.query for gap in admin_service.get_knowledge_gaps("tenant-b", 30)] == ["b?"]

    monkeypatch.setattr(admin_service, "SHARE_RUNS_SECONDS", -1)
    langsmith.add()
    assert admin_service.get_org_stats("tenant-a", 8).query_count == 2


def test_the_trend_puts_runs_and_ratings_in_their_week(langsmith):
    langsmith.rate(langsmith.add(days_ago=1), 1, 1)
    langsmith.rate(langsmith.add(days_ago=8), 0)
    points = admin_service.get_feedback_trend("tenant-a", 3)
    assert [(p.query_count, p.feedback_count, p.feedback_positive_rate) for p in points] == [
        (0, 0, 0.0), (1, 1, 0.0), (1, 2, 1.0),
    ]


def test_organizations_with_new_feedback_are_prepared_first_and_others_take_turns(monkeypatch):
    prepared = []
    monkeypatch.setattr(admin_refresh_service, "_last_prepared", "")
    monkeypatch.setattr(admin_refresh_service, "OTHERS_PER_SYNC", 2)
    monkeypatch.setattr(admin_refresh_service, "_prepare", prepared.append)
    monkeypatch.setattr(history, "active_tenants", lambda: ["a", "b", "c", "d"])
    monkeypatch.setattr(history, "sync", lambda keys: {"d"})
    admin_refresh_service.refresh()
    assert prepared == ["d", "a", "b"]
    assert list(admin_cache._memory) == [admin_cache._version_key("d")]

    monkeypatch.setattr(history, "sync", lambda keys: set())
    admin_refresh_service.refresh()
    assert prepared[3:] == ["c", "d"]
    monkeypatch.setattr(history, "sync", lambda keys: None)
    admin_refresh_service.refresh()
    assert len(prepared) == 5


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs an empty PostgreSQL in TEST_DATABASE_URL")
def test_the_migration_matches_the_models_and_only_one_server_syncs(monkeypatch, langsmith):
    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setattr(settings, "database_url", url)
    monkeypatch.setattr(settings, "run_history_enabled", True)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    command.upgrade(config, "head")
    engine = create_engine(url)
    try:
        for model in (RunRecord, RunHistorySync):
            columns = {(c["name"], c["nullable"]) for c in inspect(engine).get_columns(model.__tablename__)}
            assert columns == {(c.name, c.nullable) for c in model.__table__.columns}
        factory = sessionmaker(bind=engine, expire_on_commit=False)
        monkeypatch.setattr(history, "get_session_factory", lambda: factory)
        for number in range(250):
            langsmith.add(days_ago=number / 10, strong_source_count=0, query="Nul \x00 byte")
        with ThreadPoolExecutor(4) as pool:
            results = list(pool.map(lambda _: history.sync(KEYS), range(4)))
        assert results.count(None) == 3
        with factory() as db:
            assert db.scalar(select(func.count()).select_from(RunRecord)) == 250
        assert sum(p.query_count for p in admin_service.get_feedback_trend("tenant-a", 8)) == 250
    finally:
        engine.dispose()
        command.downgrade(config, "base")
