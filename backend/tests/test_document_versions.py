from datetime import datetime, timedelta, timezone

import boto3
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

import test_chat_endpoint as chat
from app.core.config import settings
from app.services import document_link_service, document_store, document_version_service as versions, eval_case_service
from app.services.bedrock_kb_service import KBRetrievalResult
from app.services.retrieval import authorizer

_mock_pipeline = chat._mock_pipeline  # the same autouse stubs
read_current_acl = authorizer._current_acl  # the imported fixture replaces the original
DOCS, ARCHIVE = "docs-test", "versions-test"
PDF = "application/pdf"


@pytest.fixture
def s3(monkeypatch):
    with mock_aws():
        client = boto3.client("s3", region_name="us-east-1")
        client.create_bucket(Bucket=DOCS)
        client.create_bucket(Bucket=ARCHIVE)
        monkeypatch.setattr(settings, "s3_bucket_name", DOCS)
        monkeypatch.setattr(settings, "s3_versions_bucket_name", ARCHIVE)
        monkeypatch.setattr(settings, "bedrock_kb_id", "")
        for module in (authorizer, document_link_service, document_store, versions):
            monkeypatch.setattr(module, "get_s3_client", lambda: client)
        monkeypatch.setattr("app.api.documents.get_s3_client", lambda: client)
        monkeypatch.setattr(authorizer, "_current_acl", read_current_acl)
        client.audit = []
        monkeypatch.setattr("app.api.documents.audit_service.log_event", lambda *args: client.audit.append(args[3:]))
        chat._as_user("tenant-a", user_id="boss", is_admin=True)
        yield client
    chat.app.dependency_overrides.clear()


def _file(body, name="Leave policy.pdf"):
    return {"file": (name, body, PDF)}


def _upload(shared_with=()):
    document = chat.client.post("/documents/upload", files=_file(b"ten days")).json()
    if shared_with:
        from app.api.documents import _set_document_sharing

        _set_document_sharing(document["s3_key"], list(shared_with))
    return document["document_id"], document["s3_key"]


def _replace(document_id, body, **kwargs):
    return chat.client.post(f"/documents/{document_id}/versions", files=_file(body, **kwargs))


def _keys(s3, bucket=DOCS):
    return sorted(o["Key"] for o in s3.list_objects_v2(Bucket=bucket).get("Contents", []))


def _body(s3, key, bucket=DOCS):
    return s3.get_object(Bucket=bucket, Key=key)["Body"].read()


def _searchable(key, user_id, tenant_id="tenant-a"):
    """Whether a chunk still in the index under `key` would reach the answer model."""
    from app.core.request_context import build_internal_request_context

    context = build_internal_request_context(
        user_id=user_id, email="x@example.com", tenant_id=tenant_id, is_admin=user_id == "boss"
    )
    chunk = KBRetrievalResult("c", "text", 0.9, "doc", {}, f"https://{DOCS}.s3.amazonaws.com/{key.replace(' ', '%20')}")
    return bool(authorizer.filter_current_document_acl([chunk], context))


def test_outdated_text_is_refused_at_once_and_sharing_carries_over(s3):
    document_id, old_key = _upload(shared_with=["alice"])
    assert _searchable(old_key, "alice")

    response = _replace(document_id, b"twenty days", name="Leave policy 2027.pdf")

    assert response.status_code == 201
    new_key = f"tenant-a/{document_id}/2/Leave policy 2027.pdf"
    assert response.json() == {
        "document_id": document_id, "s3_key": new_key, "status": "uploaded", "duplicate": False, "version": 2,
    }
    assert not _searchable(old_key, "alice") and not _searchable(old_key, "boss")
    assert _searchable(new_key, "alice")
    assert not _searchable(new_key, "bob")
    # Only the newest version is where the Knowledge Base reads.
    assert _keys(s3) == [new_key, f"{new_key}.metadata.json"]
    assert _body(s3, f"tenant-a/{document_id}/1/Leave policy.pdf", ARCHIVE) == b"ten days"
    [listed] = chat.client.get("/documents").json()["documents"]
    assert (listed["filename"], listed["version"]) == ("Leave policy 2027.pdf", 2)
    assert s3.audit[-1] == ("document_replaced", "Leave policy 2027.pdf", "version 2")


def test_restoring_adds_a_version_instead_of_rewriting_history(s3):
    document_id, _ = _upload()
    _replace(document_id, b"twenty days")
    _replace(document_id, b"thirty days")

    restored = chat.client.post(f"/documents/{document_id}/versions/1/restore").json()

    assert restored["version"] == 4
    assert _body(s3, restored["s3_key"]) == b"ten days"
    history = chat.client.get(f"/documents/{document_id}/versions").json()
    assert history["current_version"] == 4
    assert [v["version"] for v in history["earlier"]] == [3, 2, 1]
    assert s3.audit[-1][-1] == "version 4, restored from version 1"
    assert chat.client.post(f"/documents/{document_id}/versions/4/restore").status_code == 404


def test_the_same_file_again_changes_nothing(s3):
    document_id, key = _upload()
    response = _replace(document_id, b"ten days").json()
    assert (response["duplicate"], response["version"]) == (True, 1)
    assert _keys(s3) == [key, f"{key}.metadata.json"]
    assert _keys(s3, ARCHIVE) == []


def test_an_earlier_version_opens_from_the_versions_bucket(s3):
    document_id, _ = _upload()
    _replace(document_id, b"twenty days")
    link = chat.client.post(f"/documents/{document_id}/versions/1/link").json()
    assert ARCHIVE in link["url"] and link["is_download"] is False
    assert chat.client.post(f"/documents/{document_id}/versions/2/link").status_code == 404


def test_deleting_a_document_deletes_its_history(s3):
    document_id, _ = _upload()
    _replace(document_id, b"twenty days")
    assert chat.client.delete(f"/documents/{document_id}").status_code == 200
    assert _keys(s3) == _keys(s3, ARCHIVE) == []


def _calls(document_id):
    base = f"/documents/{document_id}/versions"
    return [
        lambda: chat.client.post(base, files=_file(b"evil")).status_code,
        lambda: chat.client.get(base).status_code,
        lambda: chat.client.post(f"{base}/1/restore").status_code,
        lambda: chat.client.post(f"{base}/1/link").status_code,
    ]


def test_members_and_other_organizations_are_refused(s3):
    document_id, _ = _upload(shared_with=["alice"])
    _replace(document_id, b"twenty days")
    before = _keys(s3), _keys(s3, ARCHIVE)

    chat._as_user("tenant-a", user_id="alice")
    assert [call() for call in _calls(document_id)] == [403] * 4
    assert chat.client.get("/documents").json()["can_replace"] is False
    chat._as_user("tenant-b", user_id="eve", is_admin=True)
    assert [call() for call in _calls(document_id)] == [404] * 4
    assert (_keys(s3), _keys(s3, ARCHIVE)) == before


def test_off_without_a_versions_bucket(s3, monkeypatch):
    document_id, key = _upload()
    monkeypatch.setattr(settings, "s3_versions_bucket_name", "")
    assert [call() for call in _calls(document_id)] == [404] * 4
    assert chat.client.get("/documents").json()["can_replace"] is False
    assert chat.client.delete(f"/documents/{document_id}").status_code == 200


def test_a_file_the_app_does_not_accept_is_refused(s3):
    document_id, _ = _upload()
    assert _replace(document_id, b"x", name="run.exe").status_code == 400
    assert _replace(document_id, b"").status_code == 400


@pytest.mark.parametrize("failing_write", range(1, 5))
def test_a_failure_part_way_leaves_the_document_as_it_was(s3, monkeypatch, failing_write):
    """Writes in order: archive, new file, new sidecar, delete of the old sidecar."""
    document_id, key = _upload(shared_with=["alice"])
    original_put, original_delete = s3.put_object, s3.delete_object
    writes = []

    def count(action, applied_anyway=False):
        def call(**request):
            writes.append(request["Key"])
            if len(writes) == failing_write:
                if applied_anyway:
                    action(**request)  # it worked, but the answer was lost
                raise ClientError({"Error": {"Code": "SlowDown", "Message": "arn:secret"}}, "S3")
            return action(**request)

        return call

    with monkeypatch.context() as broken:
        broken.setattr(s3, "put_object", count(original_put))
        broken.setattr(s3, "delete_object", count(original_delete, applied_anyway=True))
        response = _replace(document_id, b"twenty days")

    assert response.status_code == 502 and "arn" not in response.text
    assert _keys(s3) == [key, f"{key}.metadata.json"]
    assert _searchable(key, "alice")
    assert _replace(document_id, b"twenty days").json()["version"] == 2  # and it can be tried again


def test_a_leftover_old_file_is_not_shown_or_used(s3):
    document_id, old_key = _upload()
    _replace(document_id, b"twenty days")
    s3.put_object(Bucket=DOCS, Key=old_key, Body=b"ten days")  # its delete failed
    [listed] = chat.client.get("/documents").json()["documents"]
    assert listed["version"] == 2
    assert not _searchable(old_key, "boss")
    assert document_store.find_document_key("tenant-a", document_id).split("/")[2] == "2"


def test_only_one_of_two_admins_replacing_at_once_wins(s3, monkeypatch):
    document_id, _ = _upload()
    archive = versions._archive

    def archive_while_someone_else_does(key):
        archive(key)
        return archive(key)

    with monkeypatch.context() as race:
        race.setattr(versions, "_archive", archive_while_someone_else_does)
        assert _replace(document_id, b"mine").status_code == 409

    # The other replacement crashed: its copy must not block the document for good.
    class Later(datetime):
        @classmethod
        def now(cls, tz=None):
            return datetime.now(timezone.utc) + versions.ABANDONED_AFTER + timedelta(minutes=1)

    monkeypatch.setattr(versions, "datetime", Later)
    assert _replace(document_id, b"mine").json()["version"] == 2


def test_a_file_named_like_a_number_is_not_a_version():
    assert document_store.document_version("t/d/2027.pdf") == 1
    assert document_store.document_version("t/d/7/2027.pdf") == 7
    latest = document_store.latest_files([{"Key": f"t/d/{n}/a.pdf"} for n in (9, 10, 2)] + [{"Key": "t/e/b.pdf"}])
    assert [f["Key"] for f in latest] == ["t/d/10/a.pdf", "t/e/b.pdf"]


def test_a_saved_test_case_follows_its_document(s3):
    document_id, old_key = _upload()
    new_key = _replace(document_id, b"twenty days").json()["s3_key"]
    assert eval_case_service._newest_key("tenant-a", old_key) == new_key
    assert eval_case_service._newest_key("tenant-a", None) is None
