import os
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path
from types import SimpleNamespace

import pytest
from sqlalchemy import create_engine, func, select
from sqlalchemy.exc import OperationalError
from sqlalchemy.orm import sessionmaker

import test_chat_endpoint as chat
import test_document_versions as documents
from app.core.config import settings
from app.db.base import Base
from app.db.models import UserGroupMember
from app.models.group import GroupRequest
from app.services import group_service
from app.services.bedrock_kb_service import KBRetrievalResult, _build_retrieval_filter
from app.services.retrieval import gateway
from tests.test_tickets import _context

_mock_pipeline = chat._mock_pipeline
s3 = documents.s3
client = chat.client


@pytest.fixture(autouse=True)
def audit(monkeypatch):
    events = []
    people = [SimpleNamespace(user_id=u, email=f"{u}@example.com") for u in ("boss", "alice", "bob")]
    monkeypatch.setattr(settings, "groups_enabled", True)
    monkeypatch.setattr(settings, "rate_limit_enabled", False)
    monkeypatch.setattr(group_service.auth_service, "list_org_members", lambda tenant_id: people)
    monkeypatch.setattr(group_service.audit_service, "log_event", lambda *args, **kwargs: events.append(args[3]))
    return events


@pytest.fixture
def sessions(tmp_path, monkeypatch, audit):
    # Requested after s3, whose own stub takes no keywords.
    monkeypatch.setattr(group_service.audit_service, "log_event", lambda *args, **kwargs: audit.append(args[3]))
    engine = create_engine(f"sqlite:///{(tmp_path / 'groups.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(group_service, "get_session_factory", lambda: factory)
    yield factory
    engine.dispose()


def _group(name="HR", members=(), tenant_id="tenant-a"):
    return group_service.save_group(
        _context("boss", tenant_id), GroupRequest(name=name, member_ids=list(members))
    ).group_id


def _share(document_id, **body):
    return client.put(f"/documents/{document_id}/shares", json={"user_ids": [], **body})


def _listed(user_id):
    chat._as_user("tenant-a", user_id=user_id, is_admin=False)
    try:
        return [d["document_id"] for d in client.get("/documents").json()["documents"]]
    finally:
        chat._as_user("tenant-a", user_id="boss", is_admin=True)


def test_a_group_gives_access_only_while_someone_is_in_it(s3, sessions, audit):
    document_id, key = documents._upload()
    group = client.post("/admin/groups", json={"name": " HR ", "member_ids": ["alice"]})
    assert group.status_code == 201 and group.json()["name"] == "HR"
    group_id = group.json()["group_id"]

    shared = _share(document_id, group_ids=[group_id])
    assert shared.json()["shared_with"] == [] and shared.json()["shared_with_groups"] == [group_id]
    assert client.get(f"/documents/{document_id}/shares").json() == shared.json()
    assert documents._searchable(key, "alice") and _listed("alice") == [document_id]
    assert not documents._searchable(key, "bob") and _listed("bob") == []

    # Only the membership changes: the document isn't written or indexed again.
    client.put(f"/admin/groups/{group_id}", json={"name": "HR", "member_ids": ["bob"]})
    assert not documents._searchable(key, "alice") and _listed("alice") == []
    assert documents._searchable(key, "bob") and _listed("bob") == [document_id]

    assert client.delete(f"/admin/groups/{group_id}").status_code == 204
    assert not documents._searchable(key, "bob") and _listed("bob") == []
    assert client.get(f"/documents/{document_id}/shares").json()["shared_with_groups"] == []
    assert audit == ["document_uploaded", "group_created", "document_shared", "group_updated", "group_deleted"]


def test_the_search_and_both_later_checks_use_the_members_groups(s3, sessions, monkeypatch):
    document_id, key = documents._upload()
    group_id = _group(members=["alice"])
    _share(document_id, group_ids=[group_id])
    seen = []

    def retrieve(query, kb_id, tenant_id, user_id, is_admin, top_k, document_key, shared_with_any):
        seen.append(set(shared_with_any))
        metadata = {"tenant_id": "tenant-a", "uploaded_by": "boss", "shared_with": [group_id]}
        uri = f"https://{documents.DOCS}.s3.amazonaws.com/{key.replace(' ', '%20')}"
        return [KBRetrievalResult("c", "text", 0.9, "doc", metadata, uri)]

    monkeypatch.setattr(gateway, "retrieve_from_kb", retrieve)
    assert len(gateway.retrieve_authorized_evidence("q", "kb", _context("alice"))) == 1
    assert gateway.retrieve_authorized_evidence("q", "kb", _context("bob")) == []
    assert seen == [{"alice", group_id}, {"bob"}]


def test_a_member_in_the_most_groups_still_fits_bedrocks_limit(sessions):
    for number in range(group_service.MAX_GROUPS_PER_MEMBER):
        _group(f"Group {number}", ["alice"])
    access = group_service.access_ids(_context("alice"))
    [_, any_of] = _build_retrieval_filter("tenant-a", "alice", False, access)["andAll"]
    assert len(any_of["orAll"]) == 10

    with pytest.raises(group_service.GroupError, match="alice@example.com"):
        _group("One more", ["alice", "bob"])
    assert "One more" not in [g.name for g in group_service.list_groups("tenant-a")]
    assert group_service.access_ids(_context("bob")) == {"bob"}


def test_groups_stay_inside_their_organization(s3, sessions):
    document_id, _ = documents._upload()
    theirs = _group("Theirs", ["alice"], tenant_id="tenant-b")

    assert client.get("/admin/groups").json() == {"enabled": True, "groups": []}
    assert client.put(f"/admin/groups/{theirs}", json={"name": "Mine"}).status_code == 404
    assert client.delete(f"/admin/groups/{theirs}").status_code == 404
    assert _share(document_id, group_ids=[theirs]).status_code == 400
    assert group_service.access_ids(_context("alice")) == {"alice"}
    assert client.post("/admin/groups", json={"name": "HR", "member_ids": ["stranger"]}).status_code == 400


def test_names_are_unique_and_only_admins_manage_groups(s3, sessions):
    _group("HR")
    sales = _group("Sales")
    assert client.post("/admin/groups", json={"name": "hr"}).status_code == 400
    assert client.put(f"/admin/groups/{sales}", json={"name": "HR"}).status_code == 400
    assert client.post("/admin/groups", json={"name": "  "}).status_code == 422

    chat._as_user("tenant-a", user_id="alice", is_admin=False)
    assert client.get("/admin/groups").status_code == 403
    assert client.post("/admin/groups", json={"name": "Mine", "member_ids": ["alice"]}).status_code == 403
    assert client.delete(f"/admin/groups/{sales}").status_code == 403


def test_without_the_database_members_keep_only_their_direct_access(s3, sessions, monkeypatch):
    _, direct_key = documents._upload(shared_with=["alice"])
    group_id = _group(members=["alice"])
    monkeypatch.setattr("app.api.documents._find_duplicate_by_hash", lambda *args: None)
    by_group, group_key = documents._upload()
    _share(by_group, group_ids=[group_id])
    assert documents._searchable(group_key, "alice")

    def down():
        raise OperationalError("select", {}, Exception("down"))

    monkeypatch.setattr(group_service, "get_session_factory", lambda: down)
    assert documents._searchable(direct_key, "alice")
    assert not documents._searchable(group_key, "alice")


def test_turned_off_groups_give_no_access_and_survive_other_sharing_changes(s3, sessions, monkeypatch):
    document_id, key = documents._upload()
    group_id = _group(members=["alice"])
    _share(document_id, group_ids=[group_id])

    monkeypatch.setattr(settings, "groups_enabled", False)
    assert not documents._searchable(key, "alice")
    assert client.get("/admin/groups").json() == {"enabled": False, "groups": []}
    assert client.post("/admin/groups", json={"name": "New"}).status_code == 404
    assert _share(document_id, user_ids=["bob"]).status_code == 200  # as a page without groups sends it

    monkeypatch.setattr(settings, "groups_enabled", True)
    assert documents._searchable(key, "alice") and documents._searchable(key, "bob")


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs an empty PostgreSQL in TEST_DATABASE_URL")
def test_simultaneous_edits_leave_one_admins_member_list_on_postgres(monkeypatch):
    from alembic import command
    from alembic.config import Config

    url = os.environ["TEST_DATABASE_URL"]
    monkeypatch.setattr(settings, "database_url", url)
    config = Config()  # no ini file: loading it would reconfigure logging
    config.set_main_option("script_location", str(Path(__file__).parents[1] / "alembic"))
    command.upgrade(config, "head")
    command.check(config)
    engine = create_engine(url, pool_size=10)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(group_service, "get_session_factory", lambda: factory)
    try:
        group_id = _group()
        with pytest.raises(group_service.GroupError, match="already"):
            _group("hr")
        choices = [["alice"], ["bob"]] * 5
        with ThreadPoolExecutor(10) as pool:
            for _ in range(10):
                list(pool.map(
                    lambda ids: group_service.save_group(
                        _context("boss"), GroupRequest(name="HR", member_ids=ids), group_id
                    ),
                    choices,
                ))
                [group] = group_service.list_groups("tenant-a")
                assert group.member_ids in choices
        group_service.delete_group(_context("boss"), group_id)
        with factory() as db:
            assert db.scalar(select(func.count()).select_from(UserGroupMember)) == 0
    finally:
        engine.dispose()
        command.downgrade(config, "base")
