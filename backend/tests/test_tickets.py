import os
from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, func, select, update
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

from app.core.config import settings
from app.core.dependencies import get_current_user
from app.db.base import Base
from app.db.models import Ticket
from app.main import app
from app.models.context import ChannelType, CorrelationMetadata, RequestContext, Role
from app.models.conversation import MessageRecord
from app.models.ticket import TicketStatus, draft_reply
from app.models.user import CurrentUser
from app.services import ticket_service
from app.services.guardrail_service import GuardrailResult
from app.services.intent_router import is_new_ticket_request
from tests.test_chat_endpoint import _parse_sse

client = TestClient(app)


def _context(user_id="alice", tenant_id="tenant-a"):
    return RequestContext(
        tenant_id=tenant_id,
        user_id=user_id,
        email=f"{user_id}@example.com",
        role=Role.MEMBER,
        channel=ChannelType.WEB,
        correlation=CorrelationMetadata(correlation_id="trace-a"),
    )


def _login(user_id="alice", tenant_id="tenant-a", is_admin=False):
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id=user_id, email=f"{user_id}@example.com", tenant_id=tenant_id, is_admin=is_admin
    )


@pytest.fixture(autouse=True)
def audit(monkeypatch):
    events = []
    monkeypatch.setattr(settings, "tickets_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    monkeypatch.setattr(settings, "bedrock_guardrail_id", "")
    monkeypatch.setattr(
        ticket_service, "invoke_with_retry", lambda messages: "Laptop won't start\nIt has been dead since Monday."
    )
    monkeypatch.setattr(ticket_service.audit_service, "log_event", lambda *args, **kwargs: events.append(args[3]))
    yield events
    app.dependency_overrides.clear()


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'tickets.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(ticket_service, "get_session_factory", lambda: factory)
    yield factory
    engine.dispose()


def _draft(context=None) -> str:
    _, ticket_id = ticket_service.draft_ticket(context or _context(), "Create a ticket: laptop is dead", [])
    return ticket_id


def test_a_draft_is_not_a_ticket_until_the_user_confirms(sessions, audit):
    ticket_id = _draft()
    assert ticket_service.get_ticket(_context(), ticket_id).status is TicketStatus.DRAFT
    assert ticket_service.list_org_tickets("tenant-a") == []
    assert audit == []

    _login()
    response = client.post(f"/tickets/{ticket_id}/confirm")

    assert response.status_code == 200
    assert response.json()["status"] == "open"
    assert response.json()["title"] == "Laptop won't start"
    assert [t.ticket_id for t in ticket_service.list_org_tickets("tenant-a")] == [ticket_id]


def test_confirming_twice_returns_the_same_ticket_and_audits_once(sessions, audit):
    ticket_id = _draft()
    first = ticket_service.confirm_ticket(_context(), ticket_id)
    assert ticket_service.confirm_ticket(_context(), ticket_id) == first
    assert audit == ["ticket_created"]


@pytest.mark.parametrize(
    "stranger",
    [
        {"user_id": "bob"},
        {"user_id": "bob", "is_admin": True},  # a draft is private, even from the org's admin
        {"user_id": "alice", "tenant_id": "tenant-b"},
    ],
)
def test_nobody_else_can_see_confirm_or_cancel_a_draft(sessions, stranger):
    ticket_id = _draft()
    _login(**stranger)
    assert client.get(f"/tickets/{ticket_id}").status_code == 404
    assert client.post(f"/tickets/{ticket_id}/confirm").status_code == 404
    assert client.post(f"/tickets/{ticket_id}/cancel").status_code == 404
    assert client.post(f"/admin/tickets/{ticket_id}/resolve").status_code in (403, 404)
    assert ticket_service.get_ticket(_context(), ticket_id).status is TicketStatus.DRAFT


def test_a_cancelled_draft_cannot_be_confirmed(sessions):
    ticket_id = _draft()
    _login()
    assert client.post(f"/tickets/{ticket_id}/cancel").json()["status"] == "cancelled"
    assert client.post(f"/tickets/{ticket_id}/confirm").status_code == 409


def test_a_created_ticket_cannot_be_cancelled(sessions):
    ticket_id = _draft()
    ticket_service.confirm_ticket(_context(), ticket_id)
    _login()
    assert client.post(f"/tickets/{ticket_id}/cancel").status_code == 409
    assert ticket_service.get_ticket(_context(), ticket_id).status is TicketStatus.OPEN


def test_an_expired_draft_cannot_be_confirmed(sessions):
    ticket_id = _draft()
    with sessions.begin() as db:
        db.execute(update(Ticket).values(draft_expires_at=datetime.now(timezone.utc) - timedelta(seconds=1)))
    _login()
    assert client.get(f"/tickets/{ticket_id}").json()["status"] == "expired"
    assert client.post(f"/tickets/{ticket_id}/confirm").status_code == 409
    assert ticket_service.list_org_tickets("tenant-a") == []


def test_only_an_admin_of_the_same_org_lists_and_resolves(sessions, audit):
    ticket_id = _draft()
    ticket_service.confirm_ticket(_context(), ticket_id)

    _login()
    assert client.get("/admin/tickets").status_code == 403
    assert client.post(f"/admin/tickets/{ticket_id}/resolve").status_code == 403
    _login("eve", "tenant-b", is_admin=True)
    assert client.get("/admin/tickets").json()["tickets"] == []
    assert client.post(f"/admin/tickets/{ticket_id}/resolve").status_code == 404

    _login("boss", is_admin=True)
    assert client.get("/admin/tickets").json()["tickets"][0]["user_email"] == "alice@example.com"
    assert client.post(f"/admin/tickets/{ticket_id}/resolve").json()["status"] == "resolved"
    assert client.post(f"/admin/tickets/{ticket_id}/resolve").json()["status"] == "resolved"
    assert audit == ["ticket_created", "ticket_resolved"]


def test_a_request_without_a_problem_asks_for_details(sessions, monkeypatch):
    monkeypatch.setattr(ticket_service, "invoke_with_retry", lambda messages: "NEEDS_DETAILS")
    reply, ticket_id = ticket_service.draft_ticket(_context(), "Create a ticket", [])
    assert (reply, ticket_id) == (ticket_service.NEEDS_DETAILS_REPLY, None)
    # The wording we suggest must itself be understood as a ticket request.
    assert is_new_ticket_request("Create a ticket: my laptop won't start")
    with sessions() as db:
        assert db.scalar(select(func.count()).select_from(Ticket)) == 0


def test_the_users_own_words_are_used_when_the_model_is_down(sessions, monkeypatch):
    monkeypatch.setattr(ticket_service, "invoke_with_retry", lambda messages: None)
    assert ticket_service.get_ticket(_context(), _draft()).title == "Create a ticket: laptop is dead"


def test_secrets_are_not_stored_in_a_ticket(sessions, monkeypatch):
    secret = "AKIAIOSFODNN7EXAMPLE"
    monkeypatch.setattr(ticket_service, "invoke_with_retry", lambda messages: f"AWS access fails\nMy key is {secret}")
    assert secret not in ticket_service.get_ticket(_context(), _draft()).description


def test_a_blocked_message_makes_no_draft(sessions, monkeypatch):
    monkeypatch.setattr(
        ticket_service, "check_content", lambda text, source: GuardrailResult(intervened=True, output_text="Blocked.")
    )
    assert ticket_service.draft_ticket(_context(), "Create a ticket: bad", []) == ("Blocked.", None)


@pytest.mark.parametrize(
    ("message", "expected"),
    [
        ("Create an IT ticket", True),
        ("Laptop kharab hai, ticket bana do", True),
        ("Please cancel my leave", False),
        ("Cancel my ticket", False),
        ("How do I create a ticket?", False),
    ],
)
def test_only_new_tickets_are_drafted(message, expected):
    assert is_new_ticket_request(message) is expected


def test_a_reopened_chat_knows_which_ticket_a_reply_drafted():
    def ticket_id(role, content):
        return MessageRecord(role=role, content=content, created_at=datetime.now(timezone.utc)).ticket_id

    reply = draft_reply("TKT-0123456789")
    assert ticket_id("assistant", reply) == "TKT-0123456789"
    assert ticket_id("user", reply) is None
    assert ticket_id("assistant", f"The policy says: {reply}") is None


@pytest.fixture
def saved_messages(monkeypatch):
    saved = []

    class _Conversation:
        conversation_id = "conversation-1"

    monkeypatch.setattr("app.api.chat.create_conversation", lambda context, title: _Conversation)
    monkeypatch.setattr("app.api.chat.append_message", lambda *args: saved.append(args[2:4]))
    monkeypatch.setattr("app.api.chat.touch_conversation", lambda *args: None)
    return saved


def test_chat_offers_the_draft(sessions, saved_messages):
    _login()
    events = _parse_sse(client.post("/chat/query", json={"query": "Create a ticket: laptop is dead"}).text)

    ticket_id = next(e["ticket_id"] for e in events if e["type"] == "ticket")
    assert events[-1]["type"] == "done"
    assert saved_messages[-1] == ("assistant", draft_reply(ticket_id))
    assert ticket_service.get_ticket(_context(), ticket_id).status is TicketStatus.DRAFT


def test_chat_reports_a_database_failure_and_saves_nothing(monkeypatch, saved_messages):
    def _down():
        raise OperationalError("connect", {}, Exception("refused"))

    monkeypatch.setattr(ticket_service, "get_session_factory", _down)
    _login()
    events = _parse_sse(client.post("/chat/query", json={"query": "Create a ticket: laptop is dead"}).text)
    assert events[-1]["type"] == "error"
    assert saved_messages == []


def test_everything_is_off_by_default(monkeypatch, saved_messages):
    monkeypatch.setattr(settings, "tickets_enabled", False)
    _login(is_admin=True)
    events = _parse_sse(client.post("/chat/query", json={"query": "Create a ticket: laptop is dead"}).text)
    assert "not configured" in next(e["text"] for e in events if e["type"] == "token")
    assert not any(e["type"] == "ticket" for e in events)
    assert client.get("/admin/tickets").json() == {"enabled": False, "tickets": []}
    assert client.post("/tickets/TKT-0123456789/confirm").status_code == 404


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs an empty PostgreSQL in TEST_DATABASE_URL")
def test_simultaneous_confirms_create_one_ticket_on_postgres(monkeypatch, audit):
    """SQLite serializes writers, so only PostgreSQL can show the race."""
    from alembic import command
    from alembic.config import Config

    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setattr(settings, "database_url", url)
    config = Config()  # no ini file: loading it would reconfigure logging
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    command.upgrade(config, "head")
    engine = create_engine(url, pool_size=10)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(ticket_service, "get_session_factory", lambda: factory)
    try:
        ticket_ids = [_draft() for _ in range(20)]
        with ThreadPoolExecutor(10) as pool:
            for ticket_id in ticket_ids:
                results = list(pool.map(lambda _: ticket_service.confirm_ticket(_context(), ticket_id), range(10)))
                assert {r.status for r in results} == {TicketStatus.OPEN}
        assert audit == ["ticket_created"] * len(ticket_ids)
    finally:
        engine.dispose()
        command.downgrade(config, "base")
