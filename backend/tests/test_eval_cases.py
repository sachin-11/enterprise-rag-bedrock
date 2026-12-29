import json
import os
import sys
import uuid
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.dependencies import get_current_user
from app.db.base import Base
from app.db.models import EvalCase
from app.evaluation import runner
from app.evaluation.dataset import Identity
from app.evaluation.gate import feedback_failures
from app.main import app
from app.models.eval_case import EvalCaseRequest
from app.models.user import CurrentUser
from app.services import admin_service, eval_case_service
from scripts import run_eval
from tests.test_tickets import _context

client = TestClient(app)
NOW = datetime.now(timezone.utc)


def _run(query, tenant_id="tenant-a", user_id="bob", role="member", answer="Ten days.", minutes_ago=0, **inputs):
    return SimpleNamespace(
        id=uuid.uuid4(),
        start_time=NOW - timedelta(minutes=minutes_ago),
        inputs={"query": query, "chat_history": [], **inputs},
        outputs={"output": [["run_id", "x"], ["token", answer]]},
        extra={"metadata": {"tenant_id": tenant_id, "user_id": user_id, "role": role}},
    )


class FakeLangSmith:
    def __init__(self):
        self.runs = []
        self.ratings = []

    def add(self, run, *scores):
        self.runs.append(run)
        for order, score in enumerate(scores):
            self.ratings.append(
                SimpleNamespace(run_id=run.id, score=score, comment=None, created_at=NOW + timedelta(seconds=order))
            )
        return str(run.id)

    def list_runs(self, run_ids=None, id=None, filter=None, **kwargs):
        ids = run_ids or id
        if ids is not None:
            return [r for r in self.runs if str(r.id) in ids]
        assert 'eq(feedback_key, "user_score"), eq(feedback_score, 0)' in filter
        disliked = {f.run_id for f in self.ratings if not f.score}
        return [
            r for r in self.runs
            if r.id in disliked and f'eq(metadata_value, "{r.extra["metadata"]["tenant_id"]}")' in filter
        ]

    def list_feedback(self, run_ids, feedback_key):
        return [f for f in reversed(self.ratings) if str(f.run_id) in run_ids]


def _login(is_admin=True, tenant_id="tenant-a"):
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="alice", email="alice@example.com", tenant_id=tenant_id, is_admin=is_admin
    )


@pytest.fixture(autouse=True)
def audit(monkeypatch):
    events = []
    monkeypatch.setattr(settings, "feedback_cases_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    monkeypatch.setattr(eval_case_service.audit_service, "log_event", lambda *args, **kwargs: events.append(args[3]))
    _login()
    yield events
    app.dependency_overrides.clear()


@pytest.fixture
def langsmith(monkeypatch):
    fake = FakeLangSmith()
    monkeypatch.setattr(admin_service, "_langsmith_client", lambda: fake)
    return fake


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'cases.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(eval_case_service, "get_session_factory", lambda: factory)
    yield factory
    engine.dispose()


def _listed():
    return [a["question"] for a in client.get("/admin/downvoted-answers").json()["answers"]]


def _save(run_id, **body):
    return client.put(f"/admin/eval-cases/{run_id}", json={"answerable": True, "expected_answer": "Twenty.", **body})


def test_lists_this_orgs_answers_whose_latest_rating_is_a_thumbs_down(sessions, langsmith):
    langsmith.add(_run("older", minutes_ago=5), 0)
    langsmith.add(_run("newer"), 1, 0)
    langsmith.add(_run("changed their mind"), 0, 1)
    langsmith.add(_run("liked"), 1)
    langsmith.add(_run("other org", tenant_id="tenant-b"), 0)

    assert _listed() == ["newer", "older"]


def test_a_saved_case_leaves_the_list_and_outlives_its_trace(sessions, langsmith, audit):
    run_id = langsmith.add(_run("How many days?"), 0)

    assert _save(run_id).status_code == 200
    assert _listed() == []

    langsmith.runs.clear()
    assert _save(run_id, expected_answer=" Twenty-one. ").json()["expected_answer"] == "Twenty-one."
    [case] = client.get("/admin/eval-cases").json()["cases"]
    assert (case["question"], case["expected_answer"]) == ("How many days?", "Twenty-one.")
    assert audit == ["eval_case_saved", "eval_case_saved"]


def test_a_case_replays_the_question_as_the_person_who_asked(sessions, langsmith, monkeypatch):
    monkeypatch.setattr(eval_case_service, "find_document_key", lambda tenant_id, document_id: None)  # deleted since
    history = [{"role": "user", "content": "Leave policy? password: hunter2hunter2"}, {"role": "assistant", "content": "Yes."}]
    asked = _run(
        "And for managers?", role="admin", chat_history=history, history_summary="About leave.", document_key="a/b.pdf"
    )
    _save(langsmith.add(asked, 0))
    _save(langsmith.add(_run("Who won?", minutes_ago=1), 0), answerable=False, expected_answer="ignored")

    by_question = {c.question: c for c in eval_case_service.load_feedback_cases("tenant-a")}
    case = by_question["And for managers?"]
    assert case.identity == Identity(tenant_id="tenant-a", user_id="bob", is_admin=True)
    assert (case.category, case.ground_truth_answer) == ("feedback", "Twenty.")
    assert (case.history_summary, case.document_key) == ("About leave.", "a/b.pdf")
    assert "hunter2" not in case.history[0].content
    unanswerable = by_question["Who won?"]
    assert (unanswerable.category, unanswerable.answerable) == ("unanswerable", False)
    assert unanswerable.ground_truth_answer == eval_case_service.NOT_IN_DOCUMENTS
    assert unanswerable.identity.is_admin is False


def test_dismissing_can_be_undone_and_stores_no_conversation(sessions, langsmith, audit):
    run_id = langsmith.add(_run("Private question"), 0)

    assert client.post(f"/admin/downvoted-answers/{run_id}/dismiss").status_code == 204
    assert _listed() == []
    assert client.get("/admin/eval-cases").json()["cases"] == []
    with sessions() as db:
        assert db.get(EvalCase, ("tenant-a", run_id)).question == ""

    assert client.delete(f"/admin/eval-cases/{run_id}").status_code == 204
    assert _listed() == ["Private question"]
    assert audit == []


def test_dismissing_a_saved_case_keeps_it_and_a_dismissed_answer_can_be_saved(sessions, langsmith):
    run_id = langsmith.add(_run("How many days?"), 0)
    client.post(f"/admin/downvoted-answers/{run_id}/dismiss")
    assert _save(run_id).json()["question"] == "How many days?"

    client.post(f"/admin/downvoted-answers/{run_id}/dismiss")
    assert len(client.get("/admin/eval-cases").json()["cases"]) == 1


def test_another_org_cannot_use_read_or_delete_a_case(sessions, langsmith):
    run_id = langsmith.add(_run("Secret plan?"), 0)
    _save(run_id)
    _login(tenant_id="tenant-b")

    assert _save(run_id).status_code == 404
    assert client.post(f"/admin/downvoted-answers/{run_id}/dismiss").status_code == 404
    assert client.delete(f"/admin/eval-cases/{run_id}").status_code == 404
    assert client.get("/admin/eval-cases").json()["cases"] == []
    assert eval_case_service.load_feedback_cases("tenant-b") == []
    assert len(eval_case_service.load_feedback_cases("tenant-a")) == 1


def test_only_admins_and_only_when_turned_on(sessions, langsmith, monkeypatch):
    run_id = langsmith.add(_run("How many days?"), 0)
    calls = [
        ("GET", "/admin/downvoted-answers"),
        ("GET", "/admin/eval-cases"),
        ("POST", f"/admin/downvoted-answers/{run_id}/dismiss"),
        ("PUT", f"/admin/eval-cases/{run_id}"),
        ("DELETE", f"/admin/eval-cases/{run_id}"),
    ]
    body = {"answerable": True, "expected_answer": "x"}
    _login(is_admin=False)
    assert [client.request(m, url, json=body).status_code for m, url in calls] == [403] * 5

    _login()
    monkeypatch.setattr(settings, "feedback_cases_enabled", False)
    assert client.get("/admin/downvoted-answers").json() == {"enabled": False, "answers": []}
    assert [client.request(m, url, json=body).status_code for m, url in calls[2:]] == [404] * 3


def test_an_answerable_case_needs_an_answer(sessions, langsmith):
    run_id = langsmith.add(_run("How many days?"), 0)
    assert _save(run_id, expected_answer="  ").status_code == 422
    assert _save("not-a-uuid").status_code == 422


# --- Running them -------------------------------------------------------------


def test_the_eval_run_is_private_untraced_and_lists_what_is_still_wrong(sessions, langsmith, monkeypatch, tmp_path, capsys):
    from langsmith.utils import tracing_is_enabled

    _save(langsmith.add(_run("How many days?"), 0))
    _save(langsmith.add(_run("Who won?", minutes_ago=1), 0), answerable=False)
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    traced, contexts = [], []

    async def fake_pipeline(question, history, kb_id, context, history_summary="", **kwargs):
        traced.append(tracing_is_enabled())
        contexts.append((context.tenant_id, context.user_id))
        kwargs["on_evidence"]([], [])
        yield "token", "Not in the documents."

    async def refused(*args):
        return SimpleNamespace(behavior="refused", correctness="incorrect")

    async def no_support(*args):
        return None

    monkeypatch.setattr(runner, "_run_rag_pipeline", fake_pipeline)
    monkeypatch.setattr(runner, "judge_answer", refused)
    monkeypatch.setattr(runner, "judge_citation_support", no_support)
    monkeypatch.setattr("app.core.llm.get_chat_llm", lambda *args, **kwargs: object())
    monkeypatch.setattr(settings, "bedrock_kb_id", "kb")
    monkeypatch.setattr(settings, "llm_fallback_provider", settings.llm_fallback_provider)
    monkeypatch.setattr(run_eval, "PRIVATE_DIR", tmp_path / "private")
    command = ["run_eval.py", "--suite", "quality", "--dataset", "feedback", "--tenant", "tenant-a", "--skip-ragas"]
    monkeypatch.setattr(sys, "argv", command)

    assert run_eval.main() == 0
    monkeypatch.setattr(sys, "argv", [*command, "--gate"])
    assert run_eval.main() == 1

    assert not any(traced)
    assert set(contexts) == {("tenant-a", "bob")}
    out = capsys.readouterr().out
    assert "Wrong or not judged: 1 of 2" in out
    report = json.loads(next((tmp_path / "private").glob("report_*.json")).read_text(encoding="utf-8"))
    assert [f.split(" (")[0] for f in feedback_failures(report)] == ["'How many days?'"]


@pytest.mark.parametrize(
    "args",
    [
        ["--suite", "quality", "--dataset", "feedback"],
        ["--dataset", "feedback", "--tenant", "tenant-a"],
        ["--suite", "quality", "--tenant", "tenant-a"],
    ],
)
def test_feedback_runs_need_a_tenant_and_only_the_quality_suite(monkeypatch, args):
    monkeypatch.setattr(sys, "argv", ["run_eval.py", *args])
    with pytest.raises(SystemExit) as error:
        run_eval.main()
    assert error.value.code == 2


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs an empty PostgreSQL in TEST_DATABASE_URL")
def test_simultaneous_reviews_leave_one_case_on_postgres(monkeypatch, langsmith):
    from alembic import command
    from alembic.config import Config

    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setattr(settings, "database_url", url)
    config = Config()
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    command.upgrade(config, "head")
    engine = create_engine(url, pool_size=10)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(eval_case_service, "get_session_factory", lambda: factory)
    run_ids = [langsmith.add(_run(f"Question {i}", chat_history=[{"role": "user", "content": "Hi"}]), 0) for i in range(10)]

    def review(run_id, i):
        if i % 2:
            return eval_case_service.dismiss(_context(), run_id)
        return eval_case_service.save_case(_context(), run_id, EvalCaseRequest(answerable=True, expected_answer=str(i)))

    try:
        with ThreadPoolExecutor(10) as pool:
            for run_id in run_ids:
                list(pool.map(lambda i: review(run_id, i), range(10)))
        cases = eval_case_service.load_feedback_cases("tenant-a")
        assert sorted(c.question for c in cases) == sorted(f"Question {i}" for i in range(10))
        eval_case_service.remove(_context(), run_ids[0])
        assert len(eval_case_service.list_cases("tenant-a")) == 9
    finally:
        engine.dispose()
        command.downgrade(config, "base")
