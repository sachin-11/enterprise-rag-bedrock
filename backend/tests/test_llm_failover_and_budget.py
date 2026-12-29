"""The real OpenAI and Anthropic SDKs against a local fake server: no outside calls."""

import asyncio
import json
import threading
from datetime import date
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

import anthropic
import openai
import pytest
from fastapi.testclient import TestClient
from langchain_core.messages import HumanMessage
from redis.exceptions import ConnectionError as RedisConnectionError

from app.api import chat
from app.core import llm
from app.core.config import settings
from app.main import app
from app.services import budget_service
from tests.test_chat_endpoint import _as_user, _mock_pipeline, _parse_sse  # noqa: F401  (autouse fixture)

OPENAI_TOKENS, ANTHROPIC_TOKENS = 15, 27
_build_answer_llm = chat._get_answer_llm.__wrapped__  # uncached; the imported fixture replaces the original
client = TestClient(app)


class FakeProviders:
    """Set `openai_mode` to "ok", "cut" (dies after the first text) or an HTTP status."""

    def __init__(self):
        self.openai_mode = "ok"
        self.anthropic_status = 200
        self.calls = []
        fake = self

        class Handler(BaseHTTPRequestHandler):
            def log_message(self, *args):
                pass

            def do_POST(self):
                body = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
                provider = "anthropic" if self.path.endswith("/messages") else "openai"
                fake.calls.append(provider)
                getattr(fake, f"_{provider}")(self, body)

        self.server = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self.url = f"http://127.0.0.1:{self.server.server_port}"
        threading.Thread(target=self.server.serve_forever, daemon=True).start()

    @staticmethod
    def _send(handler, status, content_type, body):
        handler.send_response(status)
        handler.send_header("Content-Type", content_type)
        handler.end_headers()
        handler.wfile.write(body.encode())

    def _openai(self, handler, body):
        if isinstance(self.openai_mode, int):
            return self._send(handler, self.openai_mode, "application/json", '{"error": {"message": "broken"}}')
        usage = {"prompt_tokens": 10, "completion_tokens": 5, "total_tokens": OPENAI_TOKENS}
        base = {"id": "1", "created": 1, "model": "m"}
        if not body.get("stream"):
            choice = {"index": 0, "message": {"role": "assistant", "content": "from openai"}, "finish_reason": "stop"}
            reply = {**base, "object": "chat.completion", "choices": [choice], "usage": usage}
            return self._send(handler, 200, "application/json", json.dumps(reply))
        assert body["stream_options"] == {"include_usage": True}
        chunk = {**base, "object": "chat.completion.chunk"}
        first = {**chunk, "choices": [{"index": 0, "delta": {"role": "assistant", "content": "From openai. "}}]}
        if self.openai_mode == "cut":
            error = {"error": {"message": "broken midway", "type": "server_error"}}
            return self._send(handler, 200, "text/event-stream", "".join(f"data: {json.dumps(e)}\n\n" for e in (first, error)))
        last = {**chunk, "choices": [{"index": 0, "delta": {"content": "Done."}, "finish_reason": "stop"}]}
        events = [first, last, {**chunk, "choices": [], "usage": usage}]
        text = "".join(f"data: {json.dumps(e)}\n\n" for e in events) + "data: [DONE]\n\n"
        self._send(handler, 200, "text/event-stream", text)

    def _anthropic(self, handler, body):
        if self.anthropic_status != 200:
            error = {"type": "error", "error": {"type": "api_error", "message": "broken"}}
            return self._send(handler, self.anthropic_status, "application/json", json.dumps(error))
        message = {"id": "1", "type": "message", "role": "assistant", "model": "m", "stop_sequence": None}
        text = {"type": "text", "text": "From anthropic."}
        if not body.get("stream"):
            reply = {**message, "content": [text], "stop_reason": "end_turn", "usage": {"input_tokens": 20, "output_tokens": 7}}
            return self._send(handler, 200, "application/json", json.dumps(reply))
        start = {**message, "content": [], "stop_reason": None, "usage": {"input_tokens": 20, "output_tokens": 0}}
        events = [
            {"type": "message_start", "message": start},
            {"type": "content_block_start", "index": 0, "content_block": {"type": "text", "text": ""}},
            {"type": "content_block_delta", "index": 0, "delta": {"type": "text_delta", "text": text["text"]}},
            {"type": "content_block_stop", "index": 0},
            {"type": "message_delta", "delta": {"stop_reason": "end_turn", "stop_sequence": None}, "usage": {"input_tokens": 20, "output_tokens": 7}},
            {"type": "message_stop"},
        ]
        self._send(
            handler, 200, "text/event-stream", "".join(f"event: {e['type']}\ndata: {json.dumps(e)}\n\n" for e in events)
        )


class FakeRedis:
    def __init__(self):
        self.values, self.expiries, self.is_down = {}, {}, False

    def pipeline(self):
        return self

    def incrby(self, key, amount):
        self.values[key] = self.values.get(key, 0) + amount

    def expire(self, key, seconds):
        self.expiries[key] = seconds

    def execute(self):
        self._check()

    def get(self, key):
        self._check()
        value = self.values.get(key)
        return None if value is None else str(value)

    def _check(self):
        if self.is_down:
            raise RedisConnectionError("refused")


@pytest.fixture
def providers(monkeypatch):
    fake = FakeProviders()
    monkeypatch.setenv("OPENAI_API_BASE", f"{fake.url}/v1")
    monkeypatch.setenv("OPENAI_BASE_URL", f"{fake.url}/v1")
    monkeypatch.setenv("ANTHROPIC_API_URL", fake.url)
    monkeypatch.setenv("ANTHROPIC_BASE_URL", fake.url)
    for name, value in {
        "llm_provider": "openai",
        "llm_fallback_provider": "anthropic",
        "openai_api_key": "test",
        "anthropic_api_key": "test",
        "anthropic_workspace_id": "",
        "bedrock_guardrail_id": "",
        "rate_limit_enabled": False,
        "online_eval_sample_rate": 0.0,
        "error_watchdog_enabled": False,
        "tenant_monthly_token_budget": 1000,
    }.items():
        monkeypatch.setattr(settings, name, value)
    monkeypatch.setattr(chat, "_get_answer_llm", _build_answer_llm)
    yield fake
    app.dependency_overrides.clear()
    fake.server.shutdown()
    fake.server.server_close()


@pytest.fixture
def redis(monkeypatch):
    fake = FakeRedis()
    monkeypatch.setattr(budget_service, "get_redis_client", lambda: fake)
    return fake


@pytest.fixture
def saved(monkeypatch):
    answers = []
    conversation = type("Conversation", (), {"conversation_id": "c-1"})
    monkeypatch.setattr("app.api.chat.create_conversation", lambda *args: conversation)
    monkeypatch.setattr("app.api.chat.append_message", lambda *args: answers.append(args[3]))
    monkeypatch.setattr("app.api.chat.touch_conversation", lambda *args: None)
    return answers


def _ask():
    response = client.post("/chat/query", json={"query": "What was the Q1 revenue?"})
    if response.status_code != 200:
        return response.status_code, response.json()["detail"]
    events = _parse_sse(response.text)
    return "".join(e["text"] for e in events if e["type"] == "token"), events[-1]["type"]


def _used(tenant_id):
    return budget_service.get_status(tenant_id).used


# --- fallback ---


@pytest.mark.parametrize("status", [401, 403, 404, 429, 500, 503])
def test_the_fallback_answers_when_the_main_provider_fails(providers, status):
    providers.openai_mode = status
    model = llm.get_chat_llm("fast", temperature=0)
    assert llm.message_text(model.invoke([HumanMessage("hi")])) == "From anthropic."
    assert providers.calls == ["openai", "anthropic"]  # one try each, no slow retries first


def test_the_fallback_is_not_called_when_the_main_provider_works(providers):
    llm.get_chat_llm("fast", temperature=0).invoke([HumanMessage("hi")])
    assert providers.calls == ["openai"]


def test_a_request_the_provider_rejects_is_not_sent_to_the_other_one(providers):
    providers.openai_mode = 400
    with pytest.raises(openai.BadRequestError):
        llm.get_chat_llm("fast", temperature=0).invoke([HumanMessage("hi")])
    assert providers.calls == ["openai"]


def test_tools_reach_both_providers(providers):
    providers.openai_mode = 500
    tool = {"type": "function", "function": {"name": "f", "description": "d", "parameters": {"type": "object", "properties": {}}}}
    model = llm.get_chat_llm("fast", temperature=0).bind_tools([tool])
    reply = asyncio.run(model.ainvoke([HumanMessage("hi")]))
    assert llm.message_text(reply) == "From anthropic."
    assert model.runnable.kwargs["tools"] and model.fallbacks[0].kwargs["tools"]


def test_the_judge_and_explicit_providers_never_fall_back(providers):
    assert type(llm.get_chat_llm("judge", temperature=0)).__name__ == "ChatOpenAI"
    assert type(llm.get_chat_llm("fast", temperature=0, provider="openai")).__name__ == "ChatOpenAI"


def test_a_streamed_chat_answer_switches_before_its_first_text(providers, redis, saved):
    providers.openai_mode = 503
    _as_user("tenant-a")
    assert _ask() == ("From anthropic.", "done")
    assert saved[-1] == "From anthropic."


def test_an_answer_that_breaks_midway_is_not_continued_by_the_other_model(providers, redis, saved):
    providers.openai_mode = "cut"
    _as_user("tenant-a")
    text, last_event = _ask()
    assert "anthropic" not in text.lower()
    assert last_event == "error"
    assert providers.calls == ["openai"]
    assert saved == []


def test_chat_reports_an_error_when_both_providers_are_down(providers, redis, saved, monkeypatch):
    monkeypatch.setattr(anthropic._base_client, "INITIAL_RETRY_DELAY", 0.01)
    providers.openai_mode, providers.anthropic_status = 500, 500
    _as_user("tenant-a")
    assert _ask() == ("", "error")


def test_an_admin_gets_an_answer_when_the_cache_embedding_fails(providers, redis, saved, monkeypatch):
    def _down(text):
        raise openai.APIConnectionError(request=None)

    monkeypatch.setattr("app.api.chat.embed_text", _down)
    providers.openai_mode = 503
    _as_user("tenant-a", is_admin=True)
    assert _ask() == ("From anthropic.", "done")


@pytest.mark.parametrize(
    ("fallback", "key"), [("openai", "k"), ("antropic", "k"), ("anthropic", "")]
)
def test_startup_rejects_a_fallback_that_cannot_work(monkeypatch, fallback, key):
    monkeypatch.setattr(settings, "llm_provider", "openai")
    monkeypatch.setattr(settings, "llm_fallback_provider", fallback)
    monkeypatch.setattr(settings, "anthropic_api_key", key)
    with pytest.raises(RuntimeError, match="LLM_FALLBACK_PROVIDER"):
        llm.check_fallback_settings()


# --- budget ---


@pytest.mark.parametrize(("mode", "tokens"), [("ok", OPENAI_TOKENS), (503, ANTHROPIC_TOKENS)])
def test_a_streamed_answer_is_charged_to_the_askers_organization(providers, redis, saved, mode, tokens):
    providers.openai_mode = mode
    _as_user("tenant-a")
    _ask()
    assert _used("tenant-a") == tokens
    assert _used("tenant-b") == 0
    assert set(redis.expiries) == set(redis.values)


def test_questions_stop_at_the_budget_for_that_organization_only(providers, redis, saved, monkeypatch):
    monkeypatch.setattr(settings, "tenant_monthly_token_budget", 2 * OPENAI_TOKENS)
    _as_user("tenant-a")
    assert [_ask()[1] for _ in range(2)] == ["done", "done"]

    calls = len(providers.calls)
    status, detail = _ask()
    assert status == 429
    assert "resets on 1 " in detail
    assert len(providers.calls) == calls

    _as_user("tenant-b")
    assert _ask()[1] == "done"


def test_the_budget_also_covers_the_admin_assistant(providers, redis, monkeypatch):
    monkeypatch.setattr(settings, "tenant_monthly_token_budget", 1)
    budget_service.bind_tenant("tenant-a")
    budget_service.record_tokens(5)
    _as_user("tenant-a", is_admin=True)
    assert client.post("/admin/copilot", json={"message": "hi", "history": []}).status_code == 429
    assert client.get("/admin/budget").json()["used"] == 5  # admins can still see why


def test_a_redis_outage_does_not_stop_questions(providers, redis, saved):
    redis.is_down = True
    _as_user("tenant-a", is_admin=True)
    assert _ask()[1] == "done"
    assert client.get("/admin/budget").json()["used"] is None


def test_no_budget_means_no_redis(monkeypatch):
    monkeypatch.setattr(settings, "tenant_monthly_token_budget", 0)
    monkeypatch.setattr(budget_service, "get_redis_client", lambda: pytest.fail("Redis was used"))
    budget_service.bind_tenant("tenant-a")
    budget_service.record_tokens(5)
    assert not budget_service.get_status("tenant-a").is_exhausted


def test_a_new_month_starts_from_zero(redis, monkeypatch):
    monkeypatch.setattr(settings, "tenant_monthly_token_budget", 10)
    monkeypatch.setattr(budget_service, "_today", lambda: date(2026, 12, 31))
    budget_service.bind_tenant("tenant-a")
    budget_service.record_tokens(10)
    december = budget_service.get_status("tenant-a")
    assert december.is_exhausted and december.resets_on == date(2027, 1, 1)

    monkeypatch.setattr(budget_service, "_today", lambda: date(2027, 1, 1))
    january = budget_service.get_status("tenant-a")
    assert january.used == 0 and january.resets_on == date(2027, 2, 1)
