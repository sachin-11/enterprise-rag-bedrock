"""Renaming a chat, and the title a new chat starts with."""

from types import SimpleNamespace

import pytest
from botocore.exceptions import ClientError
from fastapi.testclient import TestClient

import test_postgres_conversation_repository as pg
from app.api.chat import TITLE_MAX_CHARS, _derive_title
from app.core.dependencies import get_current_user
from app.main import app
from app.models.user import CurrentUser
from app.services import conversation_store

client = TestClient(app)
NOW = "2026-12-24T10:00:00+00:00"


@pytest.fixture(autouse=True)
def _signed_in():
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="user-a", email="a@example.com", tenant_id="tenant-a", is_admin=False
    )
    yield
    app.dependency_overrides.pop(get_current_user, None)


@pytest.fixture
def table(monkeypatch):
    """A conversations table holding one chat owned by user-a."""
    calls = []

    def update_item(**kwargs):
        calls.append(kwargs)
        if kwargs["Key"] != {"user_id": "user-a", "conversation_id": "c1"}:
            raise ClientError({"Error": {"Code": "ConditionalCheckFailedException", "Message": ""}}, "UpdateItem")
        title = kwargs["ExpressionAttributeValues"][":title"]
        return {"Attributes": {"conversation_id": "c1", "title": title, "created_at": NOW, "updated_at": NOW}}

    monkeypatch.setattr(conversation_store, "_conversations_table", lambda: SimpleNamespace(update_item=update_item))
    return calls


def test_rename_returns_the_cleaned_title(table):
    response = client.patch("/conversations/c1", json={"title": "  Leave \n policy "})
    assert response.status_code == 200
    assert response.json()["title"] == "Leave policy"
    # An unknown id must not create a new item.
    assert table[0]["ConditionExpression"] == "attribute_exists(conversation_id)"


def test_unknown_chat_is_404(table):
    assert client.patch("/conversations/other", json={"title": "x"}).status_code == 404


def test_someone_elses_chat_is_404(table):
    app.dependency_overrides[get_current_user] = lambda: CurrentUser(
        user_id="user-b", email="b@example.com", tenant_id="tenant-a", is_admin=True
    )
    assert client.patch("/conversations/c1", json={"title": "x"}).status_code == 404


@pytest.mark.parametrize("title", ["", "  \n ", "x" * 101])
def test_bad_titles_are_rejected(table, title):
    assert client.patch("/conversations/c1", json={"title": title}).status_code == 422
    assert table == []


def test_other_database_errors_are_not_reported_as_missing(monkeypatch):
    def update_item(**_):
        raise ClientError({"Error": {"Code": "AccessDeniedException", "Message": ""}}, "UpdateItem")

    monkeypatch.setattr(conversation_store, "_conversations_table", lambda: SimpleNamespace(update_item=update_item))
    with pytest.raises(ClientError):
        conversation_store.rename_conversation("user-a", "c1", "x")


def test_postgres_rename_is_limited_to_the_owner():
    repository = pg._repository()
    owner, outsider = pg._context("tenant-a", "user-a"), pg._context("tenant-b", "user-b")
    created = repository.create(owner, "Old")
    assert repository.rename(outsider, created.conversation_id, "Stolen") is None
    assert repository.rename(owner, created.conversation_id, "New").title == "New"
    assert repository.get(owner, created.conversation_id).title == "New"


@pytest.mark.parametrize(
    "query, title",
    [
        ("what is the leave policy?", "What is the leave policy?"),
        ("Hi, can you please tell me\nwhat the hotel limit is", "What the hotel limit is"),
        ("hi", "Hi"),
        ("history of the company", "History of the company"),
        ("mujhe leave policy batao", "Mujhe leave policy batao"),
        ("   ", "New conversation"),
    ],
)
def test_title_comes_from_the_question(query, title):
    assert _derive_title(query) == title


def test_long_titles_are_cut_at_a_word():
    query = "How many days of paid leave can a new employee carry over into the following year?"
    title = _derive_title(query)
    assert title == "How many days of paid leave can a new employee carry over…"
    assert len(_derive_title("क" * 200)) == TITLE_MAX_CHARS + 1
