"""The MCP server: whose documents a token reaches, and what clients see."""

import json
from datetime import timedelta
from types import SimpleNamespace

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

from app.api import chat, mcp
from app.core import dependencies
from app.core.config import settings
from app.core.dependencies import get_current_user
from app.db.base import Base
from app.db.models import ApiToken
from app.main import app
from app.models.user import CurrentUser
from app.services import api_token_service
from app.services.auth_service import AuthError, OrgMember
from app.services.bedrock_kb_service import BedrockKBError, KBRetrievalResult
from app.services.guardrail_service import GuardrailResult
from app.services.retrieval import authorizer, gateway

client = TestClient(app)


def _member(user_id, is_admin=False, enabled=True):
    return OrgMember(user_id, f"{user_id}@example.com", enabled, "CONFIRMED", is_admin)


@pytest.fixture(autouse=True)
def org(tmp_path, monkeypatch):
    """tenant-a with alice (member) and boss (admin); the test may change it."""
    engine = create_engine(f"sqlite:///{(tmp_path / 'tokens.db').as_posix()}")
    Base.metadata.create_all(engine)
    sessions = sessionmaker(bind=engine, expire_on_commit=False)
    members = {"alice": _member("alice"), "boss": _member("boss", is_admin=True)}
    state = SimpleNamespace(sessions=sessions, members=members, audit=[])
    monkeypatch.setattr(api_token_service, "get_session_factory", lambda: sessions)
    monkeypatch.setattr(
        api_token_service.auth_service,
        "list_org_members",
        lambda tenant: list(members.values()) if tenant == "tenant-a" else [],
    )
    monkeypatch.setattr(api_token_service.audit_service, "log_event", lambda *args, **_: state.audit.append(args[3]))
    for name, value in {
        "mcp_enabled": True,
        "rate_limit_enabled": False,
        "bedrock_guardrail_id": "",
        "bedrock_kb_id": "kb",
        "s3_bucket_name": "bucket",
    }.items():
        monkeypatch.setattr(settings, name, value)
    yield state
    app.dependency_overrides.clear()
    engine.dispose()


def _login(user_id, tenant_id="tenant-a", is_admin=False):
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id=user_id, email=f"{user_id}@example.com", tenant_id=tenant_id, is_admin=is_admin
    )


def _token(user_id="alice", tenant_id="tenant-a") -> str:
    _login(user_id, tenant_id)
    response = client.post("/mcp/tokens", json={"name": "Laptop"})
    assert response.status_code == 201
    app.dependency_overrides.clear()  # from here on only the token counts
    return response.json()["token"]


def _send(token, method, params=None, headers=None, **extra):
    body = {"jsonrpc": "2.0", "id": 1, "method": method, "params": params or {}, **extra}
    return client.post("/mcp", json=body, headers={"Authorization": f"Bearer {token}", **(headers or {})})


def _call(token, name, **arguments):
    result = _send(token, "tools/call", {"name": name, "arguments": arguments}).json()["result"]
    return result["content"][0]["text"], result["isError"]


# --- tokens ---


def test_the_token_is_shown_once_and_only_its_hash_is_stored(org):
    token = _token()
    with org.sessions() as db:
        row = db.scalar(select(ApiToken))
    assert token.startswith("rag_") and token not in json.dumps(vars(row), default=str)
    _login("alice")
    listed = client.get("/mcp/tokens")
    assert [t["name"] for t in listed.json()["tokens"]] == ["Laptop"]
    assert token not in listed.text and row.token_hash not in listed.text
    assert org.audit == ["api_token_created"]


def test_users_only_see_and_delete_their_own_tokens(org):
    token = _token("alice")
    _login("alice")
    token_id = client.get("/mcp/tokens").json()["tokens"][0]["token_id"]
    for user, tenant in (("boss", "tenant-a"), ("alice", "tenant-b")):
        _login(user, tenant, is_admin=True)
        assert client.get("/mcp/tokens").json()["tokens"] == []
        assert client.delete(f"/mcp/tokens/{token_id}").status_code == 404
    assert _send(token, "ping").status_code == 200

    _login("alice")
    assert client.delete(f"/mcp/tokens/{token_id}").status_code == 204
    assert _send(token, "ping").status_code == 401
    assert org.audit == ["api_token_created", "api_token_deleted"]


def test_a_user_can_hold_a_limited_number_of_tokens(org, monkeypatch):
    monkeypatch.setattr(api_token_service, "MAX_TOKENS_PER_USER", 2)
    _token(), _token(), _token("boss")
    _login("alice")
    assert client.post("/mcp/tokens", json={"name": "Third"}).status_code == 409
    with org.sessions.begin() as db:  # an expired token makes room
        first = db.scalar(select(ApiToken).where(ApiToken.user_id == "alice"))
        first.expires_at -= timedelta(days=91)
    assert client.post("/mcp/tokens", json={"name": "Third"}).status_code == 201


@pytest.mark.parametrize("name", ["", "   ", "x" * 61])
def test_a_token_needs_a_short_name(name):
    _login("alice")
    assert client.post("/mcp/tokens", json={"name": name}).status_code == 422


# --- who gets in ---


@pytest.mark.parametrize("header", [None, "Bearer ", "Bearer rag_wrong", "Basic abc"])
def test_no_access_without_a_valid_token(header):
    _login("boss", is_admin=True)  # a browser session must not open this endpoint
    response = client.post("/mcp", json={}, headers={"Authorization": header} if header else {})
    assert response.status_code == 401
    assert response.headers["WWW-Authenticate"] == "Bearer"


def test_an_expired_token_stops_working(org):
    token = _token()
    with org.sessions.begin() as db:
        db.execute(update(ApiToken).values(expires_at=api_token_service._now() - timedelta(seconds=1)))
    assert _send(token, "ping").status_code == 401


def test_a_suspended_or_removed_user_loses_access_at_once(org):
    token = _token()
    assert _send(token, "ping").status_code == 200
    org.members["alice"] = _member("alice", enabled=False)
    assert _send(token, "ping").status_code == 401
    del org.members["alice"]
    assert _send(token, "ping").status_code == 401


def test_no_access_while_the_user_cannot_be_checked(monkeypatch):
    token = _token()

    def unavailable(tenant):
        raise AuthError("secret detail")

    monkeypatch.setattr(api_token_service.auth_service, "list_org_members", unavailable)
    response = _send(token, "ping")
    assert response.status_code == 503 and "secret" not in response.text


def test_pages_from_other_origins_are_refused():
    token = _token()
    assert _send(token, "ping", headers={"Origin": "https://evil.example"}).status_code == 403
    assert _send(token, "ping", headers={"Origin": settings.cors_allowed_origins[0]}).status_code == 200


def test_everything_but_deleting_is_off_with_the_flag(monkeypatch):
    token = _token()
    monkeypatch.setattr(settings, "mcp_enabled", False)
    assert _send(token, "ping").status_code == 404
    _login("alice")
    assert client.get("/mcp/tokens").json() == {"enabled": False, "tokens": []}
    assert client.post("/mcp/tokens", json={"name": "New"}).status_code == 404
    with api_token_service.get_session_factory()() as db:
        token_id = db.scalar(select(ApiToken.token_id))
    assert client.delete(f"/mcp/tokens/{token_id}").status_code == 204


def test_calls_count_against_the_users_rate_limit(monkeypatch):
    token = _token()
    checked = []

    def check(scopes):
        checked.extend(scope.identity for scope in scopes)
        return SimpleNamespace(allowed=False, retry_after_seconds=7)

    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr(dependencies, "get_rate_limit_service", lambda: SimpleNamespace(check=check))
    response = _send(token, "ping")
    assert response.status_code == 429 and response.headers["Retry-After"] == "7"
    assert checked == ["tenant-a", "tenant-a:alice"]


# --- the tools ---


@pytest.fixture
def documents(monkeypatch):
    """Two files in tenant-a, only one shared with alice. The real access checks run."""
    shared = {"handbook.pdf": ["alice"], "salaries.pdf": []}
    searches = []

    def retrieve(query, kb_id, tenant_id, user_id, is_admin, top_k, document_key, shared_with_any=()):
        searches.append((query, tenant_id, user_id, is_admin))
        # As if the search index had not yet heard that salaries.pdf is no longer shared.
        return [
            KBRetrievalResult(
                chunk_id=name,
                text=f"Text of {name}. Card 4111 1111 1111 1111.",
                score=0.9,
                doc_name=name,
                metadata={"tenant_id": "tenant-a", "uploaded_by": "boss", "shared_with": ["alice"]},
                s3_uri=f"s3://bucket/tenant-a/{name[:4]}/{name}",
            )
            for name in shared
        ]

    def acl(sidecar_key):
        name = sidecar_key.split("/")[2].removesuffix(".metadata.json")
        return {"tenant_id": "tenant-a", "uploaded_by": "boss", "shared_with": shared[name]}

    monkeypatch.setattr(gateway, "retrieve_from_kb", retrieve)
    monkeypatch.setattr(authorizer, "_current_acl", acl)
    monkeypatch.setattr(chat, "rerank_candidates", lambda query, found, top_n: found[:top_n])
    monkeypatch.setattr(mcp, "_list_tenant_files", lambda tenant: [{"Key": f"{tenant}/{n[:4]}/{n}"} for n in shared])
    monkeypatch.setattr("app.api.documents._get_document_sharing", lambda key: acl(f"{key}.metadata.json"))
    return searches


def test_a_member_only_reaches_documents_shared_with_them(documents):
    token = _token("alice")
    text, is_error = _call(token, "search_documents", query=" hotel limit ")
    assert not is_error and "handbook.pdf" in text and "salaries" not in text
    assert documents == [("hotel limit", "tenant-a", "alice", False)]
    assert _call(token, "list_documents") == ("- handbook.pdf", False)


def test_a_role_change_applies_to_existing_tokens(org, documents):
    token = _token("alice")
    org.members["alice"] = _member("alice", is_admin=True)
    assert "salaries.pdf" in _call(token, "search_documents", query="pay")[0]
    org.members["alice"] = _member("alice")
    assert "salaries.pdf" not in _call(token, "search_documents", query="pay")[0]


def test_the_client_cannot_choose_whose_documents_are_searched(documents):
    _call(_token("alice"), "search_documents", query="pay", tenant_id="tenant-b", user_id="boss", is_admin=True)
    assert documents == [("pay", "tenant-a", "alice", False)]


def test_personal_data_is_removed_from_passages(documents):
    text, _ = _call(_token(), "search_documents", query="card")
    assert "4111" not in text and "REDACTED" in text


def test_the_guardrail_screens_queries_and_passages(documents, monkeypatch):
    token = _token()
    for blocked in ("INPUT", "OUTPUT"):
        monkeypatch.setattr(mcp, "check_content", lambda text, source: GuardrailResult(source == blocked, "Not allowed."))
        assert _call(token, "search_documents", query="x") == ("Not allowed.", True)
    assert len(documents) == 1  # a blocked query is not searched


def test_no_match_is_not_an_error(documents, monkeypatch):
    monkeypatch.setattr(gateway, "retrieve_from_kb", lambda *_: [])
    text, is_error = _call(_token(), "search_documents", query="pets")
    assert not is_error and "No passage" in text


@pytest.mark.parametrize("error", [BedrockKBError("arn:aws:secret"), RuntimeError("arn:aws:secret")])
def test_failures_do_not_show_internal_details(documents, monkeypatch, error):
    def fail(*_):
        raise error

    monkeypatch.setattr(gateway, "retrieve_from_kb", fail)
    text, is_error = _call(_token(), "search_documents", query="x")
    assert is_error and "arn" not in text


@pytest.mark.parametrize("arguments", [{}, {"query": " "}, {"query": 5}, {"query": "x" * 1001}])
def test_bad_arguments_are_explained_to_the_model(documents, arguments):
    text, is_error = _call(_token(), "search_documents", **arguments)
    assert is_error and "query" in text and documents == []


# --- the protocol ---


def test_handshake_and_tool_list():
    token = _token()
    for asked, answered in (("2025-06-18", "2025-06-18"), ("2025-11-25", "2025-11-25"), ("1999-01-01", "2025-11-25")):
        result = _send(token, "initialize", {"protocolVersion": asked}).json()["result"]
        assert result["protocolVersion"] == answered and "tools" in result["capabilities"]
    note = {"jsonrpc": "2.0", "method": "notifications/initialized"}
    response = client.post("/mcp", json=note, headers={"Authorization": f"Bearer {token}"})
    assert (response.status_code, response.content) == (202, b"")
    tools = _send(token, "tools/list").json()["result"]["tools"]
    assert [t["name"] for t in tools] == ["search_documents", "list_documents"]
    assert all(t["annotations"]["readOnlyHint"] and t["inputSchema"]["type"] == "object" for t in tools)


def test_protocol_errors():
    token = _token()
    assert _send(token, "resources/list").json()["error"]["code"] == -32601
    assert _send(token, "tools/call", {"name": "delete_documents"}).json()["error"]["code"] == -32602
    headers = {"Authorization": f"Bearer {token}"}
    assert client.get("/mcp", headers=headers).status_code == 405
    for body, code in (("{", -32700), ("[]", -32600), ('{"id": 1}', -32600)):
        response = client.post("/mcp", content=body, headers=headers)
        assert (response.status_code, response.json()["error"]["code"]) == (400, code)


def test_newer_clients_are_told_to_use_the_handshake():
    response = _send(_token(), "server/discover", headers={"MCP-Protocol-Version": "2026-07-28"})
    assert response.status_code == 400 and "error" not in response.json()
