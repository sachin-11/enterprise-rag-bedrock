"""Streaming, the "not found" reply, and what is kept when an answer fails."""

from types import SimpleNamespace

import pytest

import test_chat_endpoint as chat
from app.models.chat import NOT_FOUND_MESSAGE
from app.models.conversation import MessageRecord
from app.services.bedrock_kb_service import BedrockKBError
from app.services.pii_service import redact_pii, split_releasable

_mock_pipeline = chat._mock_pipeline  # the same autouse stubs


@pytest.fixture
def writes(monkeypatch):
    """Everything written to the conversation store, in order."""
    log = []

    def create(context, title):
        log.append(("create", title))
        return SimpleNamespace(conversation_id="new-chat")

    monkeypatch.setattr("app.api.chat.create_conversation", create)
    monkeypatch.setattr(
        "app.api.chat.append_message", lambda context, cid, role, content, *rest: log.append((role, content))
    )
    return log


def _ask(query="What was Q1 revenue?"):
    chat._as_user("tenant-a")
    return chat._parse_sse(chat.client.post("/chat/query", json={"query": query}).text)


def _tokens(events):
    return [event["text"] for event in events if event["type"] == "token"]


def _stream(monkeypatch, *pieces, then=None):
    async def astream(_messages):
        for piece in pieces:
            yield SimpleNamespace(content=piece)
        if then:
            raise then

    monkeypatch.setattr("app.api.chat._get_answer_llm", lambda: SimpleNamespace(astream=astream))


def test_scores_from_the_empty_context_bug_now_reach_the_model(monkeypatch):
    # Measured with Cohere for "how many years of experince I have ?" against a
    # resume. The old 0.2 cut-off dropped all four and the reply was "context is empty".
    from dataclasses import replace

    chunk = chat.FAKE_KB["tenant-a"][0]
    monkeypatch.setattr(
        "app.api.chat.rerank_candidates",
        lambda *args: [replace(chunk, score=score) for score in (0.1817, 0.0689, 0.0617, 0.0526)],
    )
    events = _ask()
    assert len(next(e["sources"] for e in events if e["type"] == "sources")) == 4
    assert not any(e["type"] == "not_found" for e in events)


def test_no_matching_passage_gives_the_friendly_reply_without_calling_the_model(monkeypatch, writes):
    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", lambda *args, **kwargs: [])
    monkeypatch.setattr("app.api.chat._get_answer_llm", lambda: pytest.fail("the model has nothing to read"))
    events = _ask()
    assert {"type": "not_found"} in events
    assert _tokens(events) == [NOT_FOUND_MESSAGE]
    assert events[-1] == {"type": "done"}
    assert writes[-1] == ("assistant", NOT_FOUND_MESSAGE)


def test_saved_not_found_reply_is_still_recognised_after_a_reload():
    def record(role, content):
        return MessageRecord(role=role, content=content, created_at="2026-12-24T00:00:00Z").model_dump()["not_found"]

    assert record("assistant", NOT_FOUND_MESSAGE) is True
    assert record("assistant", "Revenue grew 12% [1].") is False
    assert record("user", NOT_FOUND_MESSAGE) is False
    assert record("assistant", "I couldn\u2019t find this in your documents. They only cover leave [1].") is True


def test_reply_from_the_model_without_an_answer_is_also_marked_not_found(monkeypatch):
    _stream(monkeypatch, NOT_FOUND_MESSAGE, " They only mention revenue [1].")
    assert {"type": "not_found"} in _ask()


def test_answer_is_sent_in_pieces(monkeypatch, writes):
    _stream(monkeypatch, "Revenue ", "grew 12% [1]. ", "Costs fell", " 3% [1].")
    assert _tokens(_ask()) == ["Revenue grew 12% [1]. ", "Costs fell 3% [1]."]
    assert writes[-1] == ("assistant", "Revenue grew 12% [1]. Costs fell 3% [1].")


@pytest.fixture
def guardrail(monkeypatch):
    """Blocks any text containing BAD. Returns the checks in order."""
    checks = []

    def check(text, source):
        checks.append((source, text))
        is_bad = "BAD" in text
        return SimpleNamespace(intervened=is_bad, output_text="Blocked." if is_bad else text)

    monkeypatch.setattr("app.api.chat.settings.bedrock_guardrail_id", "gr-1")
    monkeypatch.setattr("app.api.chat.check_content", check)
    return checks


FIRST = "Revenue grew. " * 10  # long enough to be checked on its own


def test_a_guardrail_checks_every_piece_before_it_is_sent(monkeypatch, guardrail, writes):
    _stream(monkeypatch, FIRST, "Costs fell. ", "Profit rose [1].")
    tokens = _tokens(_ask())
    assert tokens == [FIRST, "Costs fell. Profit rose [1]."]
    assert [text for source, text in guardrail if source == "OUTPUT"] == tokens
    assert writes[-1] == ("assistant", "".join(tokens))


def test_a_blocked_piece_replaces_the_whole_answer(monkeypatch, guardrail, writes):
    _stream(monkeypatch, FIRST, "Something BAD.")
    events = _ask()
    assert "BAD" not in str(events)
    kinds = [event["type"] for event in events]
    assert kinds[-5:] == ["token", "blocked", "token", "conversation", "done"]
    assert _tokens(events)[-1] == "Blocked."
    assert writes[-1] == ("assistant", "Blocked.")


def test_a_blocked_first_piece_stops_the_answer(monkeypatch, guardrail):
    _stream(monkeypatch, "Something BAD. " + FIRST, then=AssertionError("must not read on"))
    assert _tokens(_ask()) == ["Blocked."]


def test_a_blocked_question_searches_nothing(monkeypatch, guardrail):
    monkeypatch.setattr("app.api.chat.retrieve_authorized_evidence", lambda *args: pytest.fail("must not search"))
    events = _ask("BAD question")
    assert _tokens(events) == ["Blocked."]
    assert not any(event["type"] == "sources" for event in events)


def test_failed_first_answer_leaves_no_chat_and_hides_the_cause(monkeypatch, writes):
    def fail(*args, **kwargs):
        raise BedrockKBError("arn:aws:bedrock:internal-detail")

    monkeypatch.setattr("app.api.chat.retrieve_authorized_evidence", fail)
    chat._as_user("tenant-a")
    body = chat.client.post("/chat/query", json={"query": "What was Q1 revenue?"}).text
    assert "internal-detail" not in body
    assert chat._parse_sse(body)[-1]["type"] == "error"
    assert writes == []


def test_answer_is_not_saved_after_the_user_stops(monkeypatch, writes):
    async def gone(self):
        return True

    monkeypatch.setattr("starlette.requests.Request.is_disconnected", gone)
    assert not any(event["type"] == "done" for event in _ask())
    assert writes == []


def test_failed_save_is_reported_after_the_answer(monkeypatch):
    def fail(*args):
        raise RuntimeError("table missing")

    monkeypatch.setattr("app.api.chat.append_message", fail)
    events = _ask()
    assert _tokens(events) and events[-1]["type"] == "error"
    assert "table missing" not in str(events)


SECRETS = [
    "Use password: hunter2hunter2 to log in. Then stop.",
    "The password:\nhunter2hunter2\nis old.",
    "api_key =\n\n  'abcdEFGH1234'\nDone. Bye.",
    "Header is Bearer\nabcdefghijklmnopqrstuvwxyz0123. Ok.",
    "Key:\n-----BEGIN RSA PRIVATE KEY-----\nMIIabc.\ndef\n-----END RSA PRIVATE KEY-----\nEnd. Yes.",
    "-----BEGIN PRIVATE KEY-----\npassword: hunter2hunter2\nMII. \n-----END PRIVATE KEY-----\nOk. Yes.",
    "Card 4111 1111 1111 1111. SSN 123-45-6789. Key AKIAABCDEFGHIJKLMNOP. Fine.",
    "Token sk-abcdefghijklmnopqrstuvwx. Next line.\n- a. b\n- c",
    "It is a secret. The password policy needs 12 characters. Ask IT.",
]


@pytest.mark.parametrize("text", SECRETS)
@pytest.mark.parametrize("size", [1, 3, 7])
def test_redacting_piece_by_piece_equals_redacting_the_whole_answer(text, size):
    sent, pending = "", ""
    for start in range(0, len(text), size):
        pending += text[start : start + size]
        ready, pending = split_releasable(pending)
        sent += redact_pii(ready).text
    assert sent + redact_pii(pending).text == redact_pii(text).text
