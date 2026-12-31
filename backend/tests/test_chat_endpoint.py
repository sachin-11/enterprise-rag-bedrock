import json
from dataclasses import replace
from datetime import datetime, timezone
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.core.dependencies import get_current_user
from app.main import app
from app.models.user import CurrentUser
from app.services import admin_service
from app.services.bedrock_kb_service import KBRetrievalResult

client = TestClient(app)

# Two fake tenants asking about the *same kind* of thing (Q1 revenue), with
# near-identical phrasing, so a bug that ignored tenant_id and matched on
# content similarity alone would still (wrongly) return the other tenant's
# chunk. Isolation must come from the tenant_id filter, not content shape.
FAKE_KB = {
    "tenant-a": [
        KBRetrievalResult(
            chunk_id="a-doc-1-chunk-0",
            text="TENANT-A-ONLY: Q1 revenue for Acme Corp was $4.2M, up 12% year over year.",
            score=0.95,
            doc_name="acme-q1-report.pdf",
            metadata={"tenant_id": "tenant-a", "uploaded_by": "test-user"},
            s3_uri="s3://test-bucket/tenant-a/doc-1/acme-q1-report.pdf",
        )
    ],
    "tenant-b": [
        KBRetrievalResult(
            chunk_id="b-doc-1-chunk-0",
            text="TENANT-B-ONLY: Q1 revenue for Globex Corp was $4.2M, up 12% year over year.",
            score=0.95,
            doc_name="globex-q1-report.pdf",
            metadata={"tenant_id": "tenant-b", "uploaded_by": "test-user"},
            s3_uri="s3://test-bucket/tenant-b/doc-1/globex-q1-report.pdf",
        )
    ],
}


def _fake_retrieve_from_kb(query_text, kb_id, tenant_id, user_id, is_admin, top_k=20, document_key=None, shared_with_any=()):
    return list(FAKE_KB.get(tenant_id, []))


def _fake_rerank(query, candidates, top_n=5):
    return candidates[:top_n]


def _as_user(
    tenant_id: str, user_id: str = "test-user", email: str = "user@example.com", is_admin: bool = False
) -> None:
    """Simulate a logged-in request as a member of `tenant_id`'s org.

    Overriding get_current_user (rather than mocking Cognito/JWT verification)
    tests exactly what chat.py actually depends on: whatever tenant_id the
    dependency resolves to, never anything client-suppliable.
    """
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id=user_id, email=email, tenant_id=tenant_id, is_admin=is_admin
    )


def _parse_sse(body: str) -> list[dict]:
    """Parses the "data: {...}\\n\\n" event stream chat_query returns into a list of dicts."""
    events = []
    for raw in body.split("\n\n"):
        raw = raw.strip()
        if not raw.startswith("data: "):
            continue
        events.append(json.loads(raw[len("data: ") :]))
    return events


class _FakeAstream:
    """Mimics ChatOpenAI.astream()'s return value: an async iterator of chunks
    exposing `.content`, the shape app/api/chat.py's streaming loop expects."""

    def __init__(self, full_text: str):
        self._full_text = full_text

    def __aiter__(self):
        return self._generate()

    async def _generate(self):
        yield SimpleNamespace(content=self._full_text)


@pytest.fixture(autouse=True)
def _mock_pipeline(monkeypatch):
    monkeypatch.setattr("app.api.chat.rewrite_query", lambda query, chat_history, history_summary="": query)
    monkeypatch.setattr("app.api.chat.generate_hyde_passage", lambda query: f"Hypothetical answer about {query}")
    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", _fake_retrieve_from_kb)
    monkeypatch.setattr("app.api.chat.rerank_candidates", _fake_rerank)
    monkeypatch.setattr(
        "app.services.retrieval.authorizer._current_acl",
        lambda key: {"tenant_id": key.split("/")[0], "uploaded_by": "test-user", "shared_with": []},
    )

    # No real OpenAI embedding calls in tests, and every test deterministically
    # exercises the full pipeline rather than depending on cache state left
    # over from a previous test (cache_service's store is module-level and
    # would otherwise persist across test functions within the same run).
    monkeypatch.setattr("app.api.chat.embed_text", lambda text: [0.0] * 1536)
    monkeypatch.setattr("app.services.cache_service.lookup", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.services.cache_service.store", lambda *args, **kwargs: None)

    mock_llm = MagicMock()
    mock_llm.astream.return_value = _FakeAstream("Revenue grew 12% year over year [1].")
    monkeypatch.setattr("app.api.chat._get_answer_llm", lambda: mock_llm)

    # DynamoDB-backed conversation history isn't under test here — chat.py's
    # own tests only care about the retrieval/answer pipeline, so history
    # persistence is stubbed out to a no-op / fixed new-conversation-id.
    monkeypatch.setattr(
        "app.api.chat.create_conversation",
        lambda context, title: SimpleNamespace(conversation_id="fake-conversation-id"),
    )
    monkeypatch.setattr("app.api.chat.append_message", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.api.chat.touch_conversation", lambda *args, **kwargs: None)
    monkeypatch.setattr("app.api.chat.get_history_summary", lambda user_id, conversation_id: ("", 0))
    monkeypatch.setattr("app.api.chat.update_history_summary", lambda *args, **kwargs: None)

    yield
    app.dependency_overrides.clear()


def test_tenant_a_never_receives_tenant_b_chunks():
    _as_user("tenant-a")
    response = client.post("/chat/query", json={"query": "What was Q1 revenue?"})

    assert response.status_code == 200
    events = _parse_sse(response.text)

    assert events[-2] == {"type": "conversation", "conversation_id": "fake-conversation-id"}

    sources = next(e["sources"] for e in events if e["type"] == "sources")
    assert len(sources) == 1
    assert sources[0]["doc_name"] == "acme-q1-report.pdf"
    assert "TENANT-A-ONLY" in sources[0]["excerpt"]
    assert "TENANT-B-ONLY" not in sources[0]["excerpt"]
    assert "globex" not in sources[0]["doc_name"].lower()

    answer = "".join(e["text"] for e in events if e["type"] == "token")
    assert "Globex" not in answer

    assert events[-1] == {"type": "done"}


def test_tenant_b_never_receives_tenant_a_chunks():
    _as_user("tenant-b")
    response = client.post("/chat/query", json={"query": "What was Q1 revenue?"})

    assert response.status_code == 200
    events = _parse_sse(response.text)

    sources = next(e["sources"] for e in events if e["type"] == "sources")
    assert len(sources) == 1
    assert sources[0]["doc_name"] == "globex-q1-report.pdf"
    assert "TENANT-B-ONLY" in sources[0]["excerpt"]
    assert "TENANT-A-ONLY" not in sources[0]["excerpt"]
    assert "acme" not in sources[0]["doc_name"].lower()


def test_unauthorized_chunks_are_removed_before_reranking(monkeypatch):
    _as_user("tenant-a")
    seen = {}
    unauthorized = KBRetrievalResult(
        chunk_id="foreign",
        text="FOREIGN SECRET",
        score=0.99,
        doc_name="foreign.pdf",
        metadata={"tenant_id": "tenant-b", "uploaded_by": "test-user"},
    )
    unshared = KBRetrievalResult(
        chunk_id="unshared",
        text="PRIVATE SECRET",
        score=0.99,
        doc_name="private.pdf",
        metadata={"tenant_id": "tenant-a", "uploaded_by": "someone-else"},
    )
    monkeypatch.setattr(
        "app.services.retrieval.gateway.retrieve_from_kb",
        lambda *args, **kwargs: [unauthorized, unshared, FAKE_KB["tenant-a"][0]],
    )

    def _rerank(query, candidates, top_n):
        seen["rerank_ids"] = [candidate.chunk_id for candidate in candidates]
        return candidates

    monkeypatch.setattr("app.api.chat.rerank_candidates", _rerank)
    response = client.post("/chat/query", json={"query": "What was Q1 revenue?"})
    events = _parse_sse(response.text)
    sources = next(event["sources"] for event in events if event["type"] == "sources")

    assert response.status_code == 200
    assert seen["rerank_ids"] == ["a-doc-1-chunk-0"]
    assert len(sources) == 1
    assert "FOREIGN SECRET" not in response.text
    assert "PRIVATE SECRET" not in response.text


def test_member_answer_does_not_use_stale_semantic_cache(monkeypatch):
    _as_user("tenant-a")

    def _unexpected_cache_access(*args, **kwargs):
        raise AssertionError("Member cache access would bypass current document ACL")

    monkeypatch.setattr("app.services.cache_service.lookup", _unexpected_cache_access)
    monkeypatch.setattr("app.services.cache_service.store", _unexpected_cache_access)

    response = client.post("/chat/query", json={"query": "What was Q1 revenue?"})

    assert response.status_code == 200
    assert any(event["type"] == "sources" for event in _parse_sse(response.text))


def test_revoked_share_is_excluded_before_reranking(monkeypatch):
    _as_user("tenant-a")
    stale_index_result = KBRetrievalResult(
        chunk_id="revoked",
        text="REVOKED SECRET",
        score=0.99,
        doc_name="revoked.pdf",
        metadata={"tenant_id": "tenant-a", "uploaded_by": "other-user", "shared_with": ["test-user"]},
        s3_uri="s3://test-bucket/tenant-a/doc-revoked/revoked.pdf",
    )
    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", lambda *args, **kwargs: [stale_index_result])
    monkeypatch.setattr(
        "app.services.retrieval.authorizer._current_acl",
        lambda key: {"tenant_id": "tenant-a", "uploaded_by": "other-user", "shared_with": []},
    )

    response = client.post("/chat/query", json={"query": "What is in the revoked document?"})
    events = _parse_sse(response.text)
    sources = next(event["sources"] for event in events if event["type"] == "sources")

    assert response.status_code == 200
    assert sources == []
    assert "REVOKED SECRET" not in response.text


def test_missing_session_cookie_returns_401():
    # No _as_user() override and no cookie on the request — exercises the
    # real get_current_user dependency, not a stand-in. Runs before any
    # streaming starts, so this is still a plain JSON 401, not an SSE event.
    response = client.post("/chat/query", json={"query": "What was Q1 revenue?"})

    assert response.status_code == 401


def test_direct_route_does_not_require_knowledge_base(monkeypatch):
    _as_user("tenant-a")
    monkeypatch.setattr("app.api.chat.settings.bedrock_kb_id", "")

    response = client.post("/chat/query", json={"query": "hello"})

    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert {"type": "route", "route": "direct"} in events
    assert not any(event["type"] == "sources" for event in events)
    assert events[-1] == {"type": "done"}


def test_hyde_failure_falls_back_to_standalone_query_as_retrieval_text(monkeypatch):
    _as_user("tenant-a")
    monkeypatch.setattr("app.api.chat.settings.hyde_enabled", True)
    monkeypatch.setattr("app.api.chat.generate_hyde_passage", lambda query: None)

    captured = {}

    def _capture_retrieve(query_text, kb_id, tenant_id, user_id, is_admin, top_k=20, document_key=None, shared_with_any=()):
        captured["query_text"] = query_text
        return []

    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", _capture_retrieve)

    response = client.post("/chat/query", json={"query": "What was Q1 revenue?"})

    assert response.status_code == 200
    assert captured["query_text"] == "What was Q1 revenue?"


def test_existing_conversation_id_is_looked_up_and_reused(monkeypatch):
    _as_user("tenant-a")

    captured = {}

    def _fake_get_conversation(context, conversation_id):
        captured["user_id"] = context.user_id
        captured["conversation_id"] = conversation_id
        return SimpleNamespace(conversation_id=conversation_id, messages=[])

    monkeypatch.setattr("app.api.chat.get_conversation", _fake_get_conversation)

    response = client.post(
        "/chat/query", json={"query": "What was Q1 revenue?", "conversation_id": "existing-convo-id"}
    )

    assert response.status_code == 200
    events = _parse_sse(response.text)
    assert events[0] == {"type": "conversation", "conversation_id": "existing-convo-id"}
    assert captured == {"user_id": "test-user", "conversation_id": "existing-convo-id"}


def test_unknown_conversation_id_returns_404(monkeypatch):
    _as_user("tenant-a")
    monkeypatch.setattr("app.api.chat.get_conversation", lambda user_id, conversation_id: None)

    # Also runs before any streaming starts (the lookup happens first), so
    # this is a plain JSON 404, same as the pre-streaming behavior.
    response = client.post("/chat/query", json={"query": "hi", "conversation_id": "does-not-exist"})

    assert response.status_code == 404


@pytest.mark.parametrize(
    ("enabled", "expected"),
    [(False, "What was Q1 revenue?"), (True, "Hypothetical answer about What was Q1 revenue?")],
)
def test_hyde_setting_controls_the_retrieval_text(monkeypatch, enabled, expected):
    _as_user("tenant-a")
    monkeypatch.setattr("app.api.chat.settings.hyde_enabled", enabled)
    seen = []
    monkeypatch.setattr(
        "app.services.retrieval.gateway.retrieve_from_kb", lambda query, *args, **kwargs: seen.append(query) or []
    )

    client.post("/chat/query", json={"query": "What was Q1 revenue?"})

    assert seen == [expected]


def test_low_scoring_evidence_reaches_the_model_but_noise_does_not(monkeypatch):
    # 0.03 is a real Cohere score for the correct chunk of a Hinglish question.
    _as_user("tenant-a")
    chunk = FAKE_KB["tenant-a"][0]
    monkeypatch.setattr(
        "app.api.chat.rerank_candidates",
        lambda query, found, top_n: [replace(chunk, score=0.03), replace(chunk, chunk_id="noise", score=0.001)],
    )

    events = _parse_sse(client.post("/chat/query", json={"query": "What was Q1 revenue?"}).text)

    sources = next(event["sources"] for event in events if event["type"] == "sources")
    assert [source["chunk_id"] for source in sources] == [chunk.chunk_id]


@pytest.mark.parametrize(("score", "strong"), [(0.03, 0), (0.6, 1)])
def test_weak_evidence_is_tagged_as_a_gap_and_not_cached(monkeypatch, score, strong):
    _as_user("tenant-a", is_admin=True)
    run = SimpleNamespace(id="run-1", extra={})
    stored = []
    monkeypatch.setattr("app.api.chat.get_current_run_tree", lambda: run)
    monkeypatch.setattr("app.services.cache_service.store", lambda *args: stored.append(args))
    monkeypatch.setattr(
        "app.api.chat.rerank_candidates",
        lambda query, found, top_n: [replace(FAKE_KB["tenant-a"][0], score=score)],
    )

    client.post("/chat/query", json={"query": "What was Q1 revenue?"})

    assert run.extra["metadata"]["source_count"] == 1
    assert run.extra["metadata"]["strong_source_count"] == strong
    # A cache hit carries no scores, so a cached gap would drop off the panel.
    assert len(stored) == strong


def test_knowledge_gaps_use_strong_sources_and_fall_back_for_older_runs(monkeypatch):
    def run(query, **metadata):
        return SimpleNamespace(
            id=query, extra={"metadata": metadata}, inputs={"query": query}, feedback_stats=None,
            start_time=datetime.now(timezone.utc), end_time=None, status="success", total_cost=None,
        )

    runs = [
        run("weak matches only", source_count=4, strong_source_count=0),
        run("answered", source_count=4, strong_source_count=1),
        run("old gap", source_count=0),
        run("old answered", source_count=2),
        run("blocked"),
    ]
    monkeypatch.setattr(
        admin_service, "_langsmith_client", lambda: SimpleNamespace(list_runs=lambda **kwargs: iter(runs))
    )

    gaps = {gap.query for gap in admin_service.get_knowledge_gaps("tenant-a")}

    assert gaps == {"weak matches only", "old gap"}


@pytest.mark.parametrize(
    ("sampled", "blocked", "scored"), [(True, False, True), (False, False, False), (True, True, False)]
)
def test_only_sampled_unblocked_answers_are_scored_with_full_evidence(monkeypatch, sampled, blocked, scored):
    _as_user("tenant-a")
    run = SimpleNamespace(id="run-1", extra={})
    calls = []

    async def _record(**kwargs):
        calls.append(kwargs)

    monkeypatch.setattr("app.api.chat.get_current_run_tree", lambda: run)
    monkeypatch.setattr("app.api.chat.online_eval_service.should_sample", lambda: sampled)
    monkeypatch.setattr("app.api.chat.online_eval_service.score_answer", _record)
    monkeypatch.setattr(
        "app.api.chat.check_content",
        lambda text, source: SimpleNamespace(intervened=blocked and source == "OUTPUT", output_text="Blocked."),
    )

    events = _parse_sse(client.post("/chat/query", json={"query": "What was Q1 revenue?"}).text)

    assert run.extra["metadata"].get("online_eval", False) is sampled
    assert len(calls) == scored
    if scored:
        assert calls[0]["tenant_id"] == "tenant-a" and calls[0]["run_id"] == "run-1"
        assert calls[0]["evidence"] == FAKE_KB["tenant-a"]
    if blocked:
        assert [e["text"] for e in events if e["type"] == "token"] == ["Blocked."]


@pytest.mark.parametrize("skipped", [False, True])
def test_progress_is_streamed_in_order_and_a_skipped_rerank_is_tagged(monkeypatch, skipped):
    _as_user("tenant-a")
    run = SimpleNamespace(id="run-1", extra={})
    monkeypatch.setattr("app.api.chat.get_current_run_tree", lambda: run)
    monkeypatch.setattr(
        "app.api.chat.rerank_candidates",
        lambda query, found, top_n: found if skipped else [replace(chunk) for chunk in found],
    )

    events = _parse_sse(client.post("/chat/query", json={"query": "What was Q1 revenue?"}).text)

    assert [e.get("stage", e["type"]) for e in events] == [
        "run_id", "searching", "ranking", "sources", "writing", "token", "conversation", "done",
    ]
    assert run.extra["metadata"]["rerank_skipped"] is skipped
