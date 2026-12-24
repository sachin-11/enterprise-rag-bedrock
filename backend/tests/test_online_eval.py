import asyncio
import uuid
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import AsyncMock, MagicMock

import pytest

from app.services import admin_service, online_eval_service as online
from app.services.auth_service import OrgMember
from app.services.bedrock_kb_service import KBRetrievalResult

CHUNK = KBRetrievalResult("c1", "PTO is 20 days.", 0.9, "pto.md", {})


@pytest.fixture(autouse=True)
def _clean_state(monkeypatch):
    for state in (online._scored_today, online._recent_grounded, online._last_alert_at):
        state.clear()
    monkeypatch.setattr(online.settings, "online_eval_sample_rate", 1.0)


@pytest.fixture
def saved(monkeypatch):
    client = MagicMock()
    monkeypatch.setattr(online, "_langsmith_client", lambda: client)
    return client.create_feedback


def _judge_replies(monkeypatch, text):
    llm = SimpleNamespace(ainvoke=AsyncMock(return_value=SimpleNamespace(content=text)))
    monkeypatch.setattr(online, "_judge_llm", lambda: llm)
    return llm


def _score(tenant="org-a"):
    earlier = [{"role": "user", "content": "How does PTO work?"}]
    asyncio.run(online.score_answer(tenant, "run-1", "How many days?", "25 days [1].", [CHUNK], earlier))


def test_sampling_is_off_at_zero_and_stops_at_the_daily_cap(monkeypatch):
    monkeypatch.setattr(online.settings, "online_eval_max_per_day", 2)
    assert [online.should_sample() for _ in range(4)] == [True, True, False, False]
    monkeypatch.setattr(online.settings, "online_eval_sample_rate", 0.0)
    online._scored_today.clear()
    assert not any(online.should_sample() for _ in range(50))


def test_scores_are_saved_on_the_run_with_the_unsupported_claims(monkeypatch, saved):
    llm = _judge_replies(monkeypatch, '{"unsupported_claims": ["25 days"], "relevant": true, "gives_requested_fact": true}')

    _score()

    by_key = {call.kwargs["key"]: call.kwargs for call in saved.call_args_list}
    assert by_key["online_grounded"]["score"] is False
    assert by_key["online_grounded"]["comment"] == '["25 days"]'
    assert by_key["online_relevant"]["score"] is True
    assert by_key["online_answered"]["score"] is True
    prompt = llm.ainvoke.call_args.args[0][1].content
    assert "PTO is 20 days." in prompt and "How does PTO work?" in prompt


@pytest.mark.parametrize("reply", ["not json", '{"relevant": true}'])
def test_judge_failure_saves_nothing(monkeypatch, saved, reply):
    _judge_replies(monkeypatch, reply)
    _score()
    saved.assert_not_called()
    assert not online._recent_grounded


def test_storage_failure_does_not_escape(monkeypatch, saved):
    _judge_replies(monkeypatch, '{"unsupported_claims": [], "relevant": true, "gives_requested_fact": true}')
    saved.side_effect = RuntimeError("LangSmith down")
    _score()


def test_low_quality_alerts_that_tenants_admins_once(monkeypatch, saved):
    members = [
        OrgMember(user_id="u1", email="admin@org-a.com", enabled=True, status="CONFIRMED", is_admin=True),
        OrgMember(user_id="u2", email="member@org-a.com", enabled=True, status="CONFIRMED", is_admin=False),
    ]
    list_members = MagicMock(return_value=members)
    send, log = MagicMock(), MagicMock()
    monkeypatch.setattr("app.services.auth_service.list_org_members", list_members)
    monkeypatch.setattr("app.services.email_service.send_admin_notification_email", send)
    monkeypatch.setattr("app.services.audit_service.log_event", log)

    _judge_replies(monkeypatch, '{"unsupported_claims": [], "relevant": true, "gives_requested_fact": true}')
    for _ in range(online.ALERT_WINDOW):
        _score()
        _score("org-b")
    _judge_replies(monkeypatch, '{"unsupported_claims": ["x"], "relevant": true, "gives_requested_fact": true}')
    for _ in range(4):
        _score()
    send.assert_not_called()  # 16 of 20 is exactly 80%
    for _ in range(5):
        _score()

    assert [call.args[0] for call in send.call_args_list] == ["admin@org-a.com"]
    list_members.assert_called_once_with("org-a")
    assert log.call_args.args[3] == "quality_alert"


def test_dashboard_reads_only_sampled_runs_of_the_tenant(monkeypatch):
    now = datetime.now(timezone.utc)

    def run(query, sampled):
        metadata = {"online_eval": True} if sampled else {}
        return SimpleNamespace(
            id=uuid.uuid4(), start_time=now, extra={"metadata": metadata}, inputs={"query": query}, app_path="/r"
        )

    good, bad, unscored, other = run("good", True), run("bad", True), run("pending", True), run("other", False)

    def feedback(row, grounded, comment=None):
        return [
            SimpleNamespace(run_id=row.id, key="online_grounded", score=grounded, comment=comment),
            SimpleNamespace(run_id=row.id, key="online_relevant", score=1, comment=None),
            SimpleNamespace(run_id=row.id, key="online_answered", score=1, comment=None),
        ]

    client = MagicMock()
    outputs = [
        SimpleNamespace(id=row.id, outputs={"output": [["run_id", "x"], ["sources", []], ["token", text]]})
        for row, text in ((good, "good answer"), (bad, "bad answer"))
    ]
    client.list_runs.side_effect = [iter([good, bad, unscored, other]), iter(outputs)]
    client.list_feedback.return_value = iter(feedback(good, 1) + feedback(bad, 0, '["25 days"]'))
    monkeypatch.setattr(admin_service, "_langsmith_client", lambda: client)

    result = admin_service.get_live_quality("org-a")

    assert '"org-a"' in client.list_runs.call_args_list[0].kwargs["filter"]
    assert str(other.id) not in client.list_feedback.call_args.kwargs["run_ids"]
    assert (result.scored_count, result.grounded_rate, result.relevant_rate, result.answered_rate) == (2, 0.5, 1.0, 1.0)
    # Only the scored runs' answers are read, and the flagged one is listed first.
    assert set(client.list_runs.call_args_list[1].kwargs["id"]) == {str(good.id), str(bad.id)}
    assert [(row.question, row.answer, row.grounded, row.issues) for row in result.answers] == [
        ("bad", "bad answer", False, ["Not supported by the documents: 25 days"]),
        ("good", "good answer", True, []),
    ]
    assert result.answers[0].langsmith_url == "https://smith.langchain.com/r"


def test_dashboard_without_scores_shows_none_not_zero(monkeypatch):
    client = MagicMock()
    client.list_runs.return_value = iter([])
    monkeypatch.setattr(admin_service, "_langsmith_client", lambda: client)
    assert admin_service.get_live_quality("org-a").grounded_rate is None
