import sys
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import MagicMock

import fitz
import pytest
from fastapi.testclient import TestClient
from redis.exceptions import ConnectionError as RedisConnectionError

import test_chat_endpoint as chat
from app.core.config import settings
from app.core.dependencies import get_current_user
from app.evaluation.dataset import CORPUS_DIR
from app.main import app
from app.models.context import DEMO_TENANT_ID
from app.models.user import CurrentUser, SignupRequest
from app.services import budget_service, demo_service, group_service, rate_limit_service
from app.services.bedrock_kb_service import KBRetrievalResult
from tests.test_tickets import _context

sys.path.insert(0, str(Path(__file__).resolve().parent.parent / "scripts"))
import seed_demo  # noqa: E402

_mock_pipeline = chat._mock_pipeline


class FakeRedis:
    """Strings with a lifetime, and the rate limit script."""

    def __init__(self):
        self.values, self.expiries, self.is_down = {}, {}, False

    def _check(self):
        if self.is_down:
            raise RedisConnectionError("refused")

    def set(self, key, value, ex):
        self._check()
        self.values[key], self.expiries[key] = value, ex

    def get(self, key):
        self._check()
        return self.values.get(key)

    def delete(self, key):
        self._check()
        self.values.pop(key, None)

    def eval(self, script, key_count, *args):
        self._check()
        keys, limits = args[:key_count], args[key_count + 1 :]
        for key in keys:
            self.values[key] = self.values.get(key, 0) + 1
        allowed = all(self.values[key] <= limit for key, limit in zip(keys, limits))
        return [int(allowed), 0 if allowed else args[key_count]]


@pytest.fixture(autouse=True)
def redis(monkeypatch, _mock_pipeline):
    fake = FakeRedis()
    monkeypatch.setattr(demo_service, "get_redis_client", lambda: fake)
    monkeypatch.setattr(budget_service, "get_redis_client", lambda: fake)
    for name, value in {
        "demo_enabled": True,
        "demo_questions_per_visitor": 2,
        "demo_questions_per_ip": 3,
        "demo_questions_per_day": 100,
        "demo_monthly_token_budget": 1000,
        "tenant_monthly_token_budget": 0,
        "rate_limit_enabled": False,
        "cookie_secure": False,
    }.items():
        monkeypatch.setattr(settings, name, value)
    return fake


def _visitor() -> TestClient:
    client = TestClient(app)
    assert client.post("/auth/demo").status_code == 204
    return client


def _ask(client, query="How many PTO days do I get?"):
    return client.post("/chat/query", json={"query": query})


def test_a_visitor_is_signed_in_without_an_account_and_out_again(redis):
    client = _visitor()
    token = client.cookies["demo_session"]
    assert all(token not in f"{key}{value}" for key, value in redis.values.items())
    assert list(redis.expiries.values()) == [demo_service.SESSION_SECONDS]
    me = client.get("/auth/me").json()
    assert (me["tenant_id"], me["is_admin"], me["is_demo"]) == (DEMO_TENANT_ID, False, True)

    client.post("/auth/logout")
    assert "demo_session" not in client.cookies
    client.cookies["demo_session"] = token  # a copied token is worthless too
    assert client.get("/auth/me").status_code == 401


def test_visitors_are_different_users():
    ids = {demo_service.get_visitor(_visitor().cookies["demo_session"]).user_id for _ in range(3)}
    assert len(ids) == 3


def test_the_demo_can_be_turned_off(monkeypatch):
    client = _visitor()
    assert client.get("/auth/demo").json() == {"enabled": True}
    monkeypatch.setattr(settings, "demo_enabled", False)
    assert client.get("/auth/demo").json() == {"enabled": False}
    assert client.get("/auth/me").status_code == 401
    assert client.post("/auth/demo").status_code == 404


def test_an_unknown_token_is_rejected():
    assert TestClient(app, cookies={"demo_session": "guess"}).get("/auth/me").status_code == 401


def test_a_real_session_comes_before_the_demo():
    client = _visitor()
    client.cookies["refresh_token"] = "real"
    assert client.get("/auth/me").status_code == 401  # so the browser refreshes the real session
    client.cookies["id_token"] = "not-a-valid-token"
    assert client.get("/auth/me").status_code == 401


def test_logging_in_ends_the_demo(monkeypatch):
    client = _visitor()
    service = "app.api.auth.auth_service"
    claims = SimpleNamespace(user_id="u", email="u@example.com", tenant_id="acme", is_admin=True)
    monkeypatch.setattr(f"{service}.login", lambda *_: SimpleNamespace(id_token="i", refresh_token="r"))
    monkeypatch.setattr(f"{service}.verify_id_token", lambda _: claims)
    response = client.post("/auth/login", json={"email": "u@example.com", "password": "x"})
    assert response.json()["is_demo"] is False
    assert "demo_session" not in client.cookies and client.cookies["id_token"] == "i"


def test_logout_deletes_cookies_across_sites(monkeypatch):
    monkeypatch.setattr(settings, "cookie_secure", True)
    monkeypatch.setattr("app.api.auth._COOKIE_SAMESITE", "none")
    cookies = TestClient(app).post("/auth/logout").headers.get_list("set-cookie")
    assert len(cookies) == 4
    assert all("SameSite=none" in cookie and "Secure" in cookie and "Max-Age=0" in cookie for cookie in cookies)


def test_nobody_can_sign_up_as_the_demo_organization():
    with pytest.raises(ValueError):
        SignupRequest(email="a@example.com", password="x", org_slug=DEMO_TENANT_ID)


def test_each_visitor_has_a_question_limit():
    client = _visitor()
    assert [_ask(client).status_code for _ in range(3)] == [200, 200, 429]
    rejected = _ask(client)
    assert "question limit for today" in rejected.json()["detail"]
    assert int(rejected.headers["Retry-After"]) == 24 * 3600


def test_new_sessions_dont_get_around_the_ip_limit():
    assert [_ask(_visitor()).status_code for _ in range(4)] == [200, 200, 200, 429]


def test_rejected_questions_dont_use_up_the_limit_for_everyone(redis):
    client = _visitor()
    for _ in range(6):
        _ask(client)
    total = rate_limit_service.RateLimitService._key(
        rate_limit_service.RateLimitScope("demo-total", DEMO_TENANT_ID, 0)
    )
    assert redis.values[total] == 2


def test_the_whole_demo_has_a_daily_limit(monkeypatch):
    monkeypatch.setattr(settings, "demo_questions_per_day", 1)
    assert [_ask(_visitor()).status_code for _ in range(2)] == [200, 429]


def test_the_demo_has_its_own_monthly_budget(redis):
    client = _visitor()
    redis.values[budget_service._key(DEMO_TENANT_ID, budget_service._today())] = 1000
    response = _ask(client)
    assert response.status_code == 429 and response.json()["detail"].startswith("The demo has used its AI budget")
    assert not budget_service.get_status("acme").is_exhausted


def test_without_redis_the_demo_stops(redis):
    client = _visitor()
    redis.is_down = True
    assert client.get("/auth/me").status_code == 503
    assert client.post("/auth/demo").status_code == 503
    assert client.post("/auth/logout").status_code == 200


def test_limits_that_cant_be_counted_stop_the_question(redis):
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="v", email="v@example.com", tenant_id=DEMO_TENANT_ID
    )
    redis.is_down = True
    assert _ask(TestClient(app)).status_code == 503


def test_long_questions_are_rejected():
    assert _ask(_visitor(), "x" * 501).status_code == 400


def test_visitors_find_only_shared_documents(monkeypatch):
    acl = {"pto": [demo_service.VISITORS_ACCESS_ID], "salaries": []}

    def found(query, kb_id, tenant_id, user_id, is_admin, top_k, document_key, shared_with_any):
        assert demo_service.VISITORS_ACCESS_ID in shared_with_any
        return [
            KBRetrievalResult(
                chunk_id=name, text=f"text of {name}", score=0.9, doc_name=f"{name}.pdf",
                metadata={"tenant_id": DEMO_TENANT_ID, "uploaded_by": "demo-admin", "shared_with": acl[name]},
                s3_uri=f"s3://test-bucket/{DEMO_TENANT_ID}/{name}/{name}.pdf",
            )
            for name in acl
        ]  # fmt: skip

    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", found)
    monkeypatch.setattr(
        "app.services.retrieval.authorizer._current_acl",
        lambda key: {"tenant_id": DEMO_TENANT_ID, "uploaded_by": "demo-admin", "shared_with": acl[key.split("/")[1]]},
    )
    body = _ask(_visitor()).text
    assert "pto.pdf" in body and "salaries" not in body


def test_other_organizations_dont_get_the_visitors_access(monkeypatch):
    monkeypatch.setattr(settings, "groups_enabled", False)
    assert group_service.access_ids(_context("alice", "acme")) == {"alice"}
    assert group_service.access_ids(_context("v", DEMO_TENANT_ID)) == {"v", demo_service.VISITORS_ACCESS_ID}


def test_visitors_cant_upload_or_connect_ai_tools(monkeypatch):
    monkeypatch.setattr(settings, "mcp_enabled", True)
    client = _visitor()
    upload = client.post("/documents/upload", files={"file": ("a.pdf", b"%PDF-1.4", "application/pdf")})
    assert upload.status_code == 403
    assert client.get("/mcp/tokens").json() == {"enabled": False, "tokens": []}
    assert client.post("/mcp/tokens", json={"name": "x"}).status_code == 403


def test_demo_answers_arent_scored(monkeypatch):
    should_sample = MagicMock(return_value=True)
    monkeypatch.setattr("app.api.chat.online_eval_service.should_sample", should_sample)
    assert _ask(_visitor()).status_code == 200
    should_sample.assert_not_called()


def test_only_starting_the_demo_counts_as_a_login_attempt(monkeypatch):
    limiter = MagicMock()
    limiter.check.return_value = rate_limit_service.RateLimitDecision(allowed=False, retry_after_seconds=9)
    monkeypatch.setattr(settings, "rate_limit_enabled", True)
    monkeypatch.setattr("app.middleware.rate_limit.get_rate_limit_service", lambda: limiter)
    client = TestClient(app, headers={"Origin": "http://localhost:3000"})
    assert client.get("/auth/demo").status_code == 200
    rejected = client.post("/auth/demo")
    assert rejected.status_code == 429
    # Without this header the browser hides the message from the page.
    assert rejected.headers["access-control-allow-origin"] == "http://localhost:3000"


@pytest.mark.parametrize("document", [d for d in seed_demo.DOCUMENTS if d.source.endswith(".md")], ids=lambda document: document.source)
def test_sample_pdfs_keep_every_word(document):
    text = (CORPUS_DIR / document.source).read_text(encoding="utf-8")
    with fitz.open(stream=seed_demo.to_pdf(text), filetype="pdf") as pdf:
        extracted = " ".join(page.get_text() for page in pdf)
    assert extracted.split() == text.replace("#", "").split()


def test_only_the_salary_document_is_hidden(monkeypatch):
    create, uploads = MagicMock(), {}
    monkeypatch.setattr(seed_demo, "create_document", create)
    monkeypatch.setattr(seed_demo, "sync_knowledge_base", lambda _: {"status": "COMPLETE"})
    monkeypatch.setattr(sys, "argv", ["seed_demo.py"])
    assert seed_demo.main() == 0 and not create.called
    monkeypatch.setattr(sys, "argv", ["seed_demo.py", "--apply"])
    assert seed_demo.main() == 0
    for call in create.call_args_list:
        assert call.args[0] == DEMO_TENANT_ID
        uploads[call.args[2]] = call.kwargs["shared_with"]
    assert [name for name, shared in uploads.items() if not shared] == ["Compensation Bands (HR only).pdf"]
