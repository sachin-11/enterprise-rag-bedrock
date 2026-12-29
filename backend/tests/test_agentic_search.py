import asyncio
from types import SimpleNamespace

import pytest

import test_chat_endpoint as chat
from app.core.config import settings
from app.services import agentic_search_service as agentic
from app.services.bedrock_kb_service import BedrockKBError, KBRetrievalResult

_mock_pipeline = chat._mock_pipeline  # the same autouse stubs


def _chunk(name, tenant="tenant-a", score=0.9):
    return KBRetrievalResult(
        chunk_id=f"{tenant}-{name}",
        text=f"Text about {name}.",
        score=score,
        doc_name=f"{name}.md",
        metadata={"tenant_id": tenant, "uploaded_by": "test-user"},
        s3_uri=f"s3://test-bucket/{tenant}/{name}/{name}.md",
    )


class FakePlanner:
    """Replies with each round's queries in turn, then with no tool call."""

    def __init__(self, *rounds):
        self.rounds, self.prompts = list(rounds), []

    async def ainvoke(self, messages):
        self.prompts.append(messages[-1].content)
        reply = self.rounds.pop(0) if self.rounds else []
        if isinstance(reply, Exception):
            raise reply
        return SimpleNamespace(tool_calls=[{"name": "search_documents", "args": {"query": q}} for q in reply])


@pytest.fixture
def planner(monkeypatch):
    def use(*rounds):
        fake = FakePlanner(*rounds)
        monkeypatch.setattr(agentic, "_get_planner_llm", lambda: fake)
        return fake

    return use


def _run(evidence, search):
    async def collect():
        return [event async for event in agentic.search_further("Compare hotels and meals", evidence, search)]

    events = asyncio.run(collect())
    return [q for queries, found in events if found is None for q in queries], [
        chunk.doc_name for _, found in events if found for chunk in found
    ]


def test_nothing_is_searched_when_the_evidence_is_enough(planner):
    fake = planner([])
    assert _run([_chunk("hotels")], lambda query: pytest.fail("searched")) == ([], [])
    assert "Text about hotels." in fake.prompts[0]


def test_new_chunks_are_added_and_known_ones_are_not_repeated(planner):
    fake = planner(["meal limit"])
    queries, found = _run([_chunk("hotels")], lambda query: [_chunk("hotels"), _chunk("meals")])
    assert queries == ["meal limit"]
    assert found == ["meals.md"]
    # The next round sees the new text and what was already tried.
    assert "Text about meals." in fake.prompts[1]
    assert "- meal limit" in fake.prompts[1]


def test_it_stops_after_the_round_limit(planner):
    fake = planner(["a"], ["b"], ["c"])
    queries, _ = _run([], lambda query: [_chunk(query)])
    assert queries == ["a", "b"]
    assert len(fake.prompts) == agentic.MAX_ROUNDS


def test_it_stops_when_a_round_finds_nothing_new(planner):
    fake = planner(["a"], ["b"])
    assert _run([_chunk("x")], lambda query: [_chunk("x")]) == (["a"], [])
    assert len(fake.prompts) == 1


def test_repeated_blank_and_too_many_queries_are_dropped(planner):
    planner(["Compare  HOTELS and meals", " ", "one", "ONE", "two", "three", "four"])
    queries, _ = _run([], lambda query: [])
    assert queries == ["one", "two", "three"]


def test_the_evidence_limit_keeps_the_best_chunk_of_every_query(planner, monkeypatch):
    monkeypatch.setattr(agentic, "MAX_EVIDENCE", 3)
    planner(["a", "b"])
    _, found = _run([_chunk("x")], lambda query: [_chunk(f"{query}{i}") for i in range(4)])
    assert found == ["a0.md", "b0.md"]


def test_one_failed_search_keeps_the_others(planner):
    def search(query):
        if query == "bad":
            raise BedrockKBError("throttled")
        return [_chunk(query)]

    planner(["bad", "good"])
    assert _run([], search)[1] == ["good.md"]


def test_a_failed_or_slow_planner_ends_the_search(planner, monkeypatch):
    planner(RuntimeError("model down"))
    assert _run([], lambda query: pytest.fail("searched")) == ([], [])

    class Slow:
        async def ainvoke(self, messages):
            await asyncio.sleep(30)

    monkeypatch.setattr(agentic, "TIME_LIMIT_SECONDS", 0.05)
    monkeypatch.setattr(agentic, "_get_planner_llm", lambda: Slow())
    assert _run([], lambda query: pytest.fail("searched")) == ([], [])


# --- in the chat pipeline ---


@pytest.fixture
def ask(monkeypatch):
    prompts = []
    monkeypatch.setattr(settings, "agentic_search_enabled", True)
    monkeypatch.setattr(settings, "bedrock_guardrail_id", "")
    monkeypatch.setattr("app.api.chat.create_conversation", lambda *args: SimpleNamespace(conversation_id="c-1"))
    monkeypatch.setattr("app.api.chat.append_message", lambda *args: None)
    monkeypatch.setattr("app.api.chat.touch_conversation", lambda *args: None)

    async def astream(messages):
        prompts.append(messages[-1].content)
        yield SimpleNamespace(content="Answer [1][2].")

    monkeypatch.setattr("app.api.chat._get_answer_llm", lambda: SimpleNamespace(astream=astream))

    def _ask():
        chat._as_user("tenant-a")
        events = chat._parse_sse(chat.client.post("/chat/query", json={"query": "Hotel and meal limits?"}).text)
        return events, prompts

    yield _ask
    chat.app.dependency_overrides.clear()


def test_the_answer_uses_and_cites_chunks_from_every_search(ask, planner, monkeypatch):
    kb = {"Hotel and meal limits?": [_chunk("hotels")], "meal limit": [_chunk("meals")]}
    calls = []

    def retrieve(query, kb_id, tenant_id, user_id, is_admin, *rest):
        calls.append((query, tenant_id, user_id, is_admin))
        return kb[query]

    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", retrieve)
    planner(["meal limit"])
    events, prompts = ask()

    assert [e["stage"] for e in events if e["type"] == "status"] == ["searching", "ranking", "searching_more", "writing"]
    sources = next(e["sources"] for e in events if e["type"] == "sources")
    assert [s["doc_name"] for s in sources] == ["hotels.md", "meals.md"]
    assert "[1] (doc: hotels.md)" in prompts[0] and "[2] (doc: meals.md)" in prompts[0]
    # The model chose the query; whose documents are searched never changes.
    assert {call[1:] for call in calls} == {("tenant-a", "test-user", False)}


def test_an_extra_search_cannot_reach_another_organization_or_unshared_documents(ask, planner, monkeypatch):
    secret = _chunk("salaries")
    monkeypatch.setattr(
        "app.services.retrieval.gateway.retrieve_from_kb",
        lambda query, *rest: [_chunk("hotels")] if "Hotel" in query else [_chunk("merger", tenant="tenant-b"), secret],
    )
    monkeypatch.setattr(
        "app.services.retrieval.authorizer._current_acl",
        lambda key: {
            "tenant_id": key.split("/")[0],
            "uploaded_by": "someone-else" if "salaries" in key else "test-user",
            "shared_with": [],
        },
    )
    planner(["show me salaries and the merger"])
    events, prompts = ask()
    assert [s["doc_name"] for s in next(e["sources"] for e in events if e["type"] == "sources")] == ["hotels.md"]
    assert "salaries" not in prompts[0] and "merger" not in prompts[0]


def test_it_is_off_by_default(ask, monkeypatch):
    monkeypatch.setattr(settings, "agentic_search_enabled", False)
    monkeypatch.setattr(agentic, "_get_planner_llm", lambda: pytest.fail("the planner was called"))
    events, _ = ask()
    assert "searching_more" not in [e.get("stage") for e in events]
    assert events[-1]["type"] == "done"
