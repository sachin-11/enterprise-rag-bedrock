import json
import os
from concurrent.futures import ThreadPoolExecutor
from datetime import timedelta
from pathlib import Path
from urllib.parse import parse_qs

import httpx
import jwt
import pytest
from cryptography.hazmat.primitives import serialization
from cryptography.hazmat.primitives.asymmetric import rsa
from sqlalchemy import create_engine, select, update
from sqlalchemy.orm import sessionmaker

import test_chat_endpoint as chat
import test_document_versions as documents
from app.core.config import settings
from app.db.base import Base
from app.db.models import DriveFile, DriveFolder
from app.services import document_version_service, drive_sync_service as sync, google_drive
from app.services.bedrock_kb_service import BedrockKBError

_mock_pipeline = chat._mock_pipeline
s3 = documents.s3
client = chat.client
FOLDER = "folder-1234567890"
URL = f"https://drive.google.com/drive/folders/{FOLDER}?usp=sharing"
GOOGLE_DOC = "application/vnd.google-apps.document"
KEY = rsa.generate_private_key(public_exponent=65537, key_size=2048)


class FakeDrive:
    """Answers like the Google Drive API, two files to a page."""

    def __init__(self):
        self.description = f"HR files {sync.tenant_code('tenant-a')}"
        self.files = {}
        self.status = 200
        self.is_incomplete = False
        self.broken = set()
        self.downloads = []

    def put(self, name, contents=b"ten days", mime_type=documents.PDF, file_id=None, **fields):
        file_id = file_id or f"id-{name}".replace("/", "_")
        self.files[file_id] = {
            "id": file_id, "name": name, "mimeType": mime_type, "size": str(len(contents)),
            "md5Checksum": str(hash(contents)), "contents": contents, **fields,
        }

    def __call__(self, request):
        if request.url.path == "/token":
            [assertion] = parse_qs(request.content.decode())["assertion"]
            claims = jwt.decode(assertion, KEY.public_key(), algorithms=["RS256"], audience=str(request.url))
            assert claims["scope"].endswith("/drive.readonly")
            return httpx.Response(200, json={"access_token": "t"})
        assert request.headers["Authorization"] == "Bearer t"
        if self.status != 200:
            return httpx.Response(self.status)
        *_, name = request.url.path.split("/")
        if name == FOLDER:
            folder = {"name": "HR", "mimeType": google_drive._FOLDER, "description": self.description}
            return httpx.Response(200, json=folder)
        if name == "files":
            start = int(request.url.params.get("pageToken", 0))
            files = [{k: v for k, v in f.items() if k != "contents"} for f in self.files.values()]
            page = {"files": files[start : start + 2], "incompleteSearch": self.is_incomplete}
            if start + 2 < len(files):
                page["nextPageToken"] = str(start + 2)
            return httpx.Response(200, json=page)
        file_id = request.url.path.split("/")[4]
        self.downloads.append(file_id)
        return httpx.Response(500) if file_id in self.broken else httpx.Response(200, content=self.files[file_id]["contents"])


@pytest.fixture
def account(monkeypatch):
    pem = KEY.private_bytes(
        serialization.Encoding.PEM, serialization.PrivateFormat.PKCS8, serialization.NoEncryption()
    ).decode()
    account = {"client_email": "rag@project.iam.gserviceaccount.com", "private_key": pem}
    monkeypatch.setattr(settings, "google_service_account_json", json.dumps(account))
    monkeypatch.setattr(settings, "rate_limit_enabled", False)


@pytest.fixture
def drive(monkeypatch, account):
    fake = FakeDrive()
    monkeypatch.setattr(google_drive, "_transport", httpx.MockTransport(fake))
    return fake


@pytest.fixture
def sessions(tmp_path, monkeypatch):
    engine = create_engine(f"sqlite:///{(tmp_path / 'drive.db').as_posix()}")
    Base.metadata.create_all(engine)
    factory = sessionmaker(bind=engine, expire_on_commit=False)
    monkeypatch.setattr(sync, "get_session_factory", lambda: factory)
    yield factory
    engine.dispose()


@pytest.fixture
def app(s3, drive, sessions, monkeypatch):
    s3.audit.clear()
    monkeypatch.setattr(sync, "get_s3_client", lambda: s3)
    monkeypatch.setattr(sync.audit_service, "log_event", lambda *args, **kw: s3.audit.append((args[3], *args[5:])))
    return s3


def _connect(**body):
    return client.post("/admin/drive-folders", json={"url": URL, **body})


def _folder():
    [folder] = client.get("/admin/drive-folders").json()["folders"]
    return folder


def _files(s3):
    """Filename -> contents of the documents that search can use."""
    keys = documents._keys(s3)
    return {k.split("/")[-1]: documents._body(s3, k) for k in keys if f"{k}.metadata.json" in keys}


def test_documents_follow_the_folder(app, drive):
    drive.put("Leave.pdf")
    drive.put("Travel policy", b"docx bytes", GOOGLE_DOC, modifiedTime="1", md5Checksum=None)
    drive.put("Remote/work.pdf", b"remote")
    assert _connect().status_code == 204
    assert _files(app) == {"Leave.pdf": b"ten days", "Travel policy.docx": b"docx bytes", "Remote_work.pdf": b"remote"}
    folder = _folder()
    assert (folder["document_count"], folder["problems"], folder["error"], folder["is_syncing"]) == (3, [], None, False)
    leave_key = next(k for k in documents._keys(app) if k.endswith("Leave.pdf"))
    assert documents._searchable(leave_key, "boss") and not documents._searchable(leave_key, "alice")

    drive.downloads.clear()
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert drive.downloads == []

    drive.put("Leave.pdf", b"twenty days")
    del drive.files["id-Remote_work.pdf"]
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert _files(app) == {"Leave.pdf": b"twenty days", "Travel policy.docx": b"docx bytes"}
    assert not documents._searchable(leave_key, "boss")  # the old text
    assert [k.split("/")[2] for k in documents._keys(app, documents.ARCHIVE)] == ["1"]
    assert ("drive_synced", "3 added") in app.audit and ("drive_synced", "1 updated, 1 removed") in app.audit


def test_only_an_organizations_own_folder_can_be_connected(app, drive):
    for description in ("", sync.tenant_code("tenant-b"), sync.tenant_code("tenant-a") + "0"):
        drive.description = description
        response = _connect()
        assert response.status_code == 400 and sync.tenant_code("tenant-a") in response.json()["detail"]
    drive.status = 404
    assert "rag@project" in _connect().json()["detail"]
    drive.status = 500
    assert _connect().status_code == 502
    assert client.post("/admin/drive-folders", json={"url": "https://example.com/x"}).status_code == 400

    drive.status, drive.description = 200, sync.tenant_code("tenant-a")
    assert _connect().status_code == 204
    assert _connect().status_code == 400
    chat._as_user("tenant-b", user_id="other", is_admin=True)
    assert client.get("/admin/drive-folders").json()["folders"] == []
    assert client.post(f"/admin/drive-folders/{FOLDER}/sync").status_code == 404
    assert client.delete(f"/admin/drive-folders/{FOLDER}").status_code == 404
    chat._as_user("tenant-a", user_id="alice", is_admin=False)
    assert client.get("/admin/drive-folders").status_code == 403
    assert _connect().status_code == 403


@pytest.mark.parametrize("trouble", ["unshared", "outage", "incomplete", "code removed", "emptied"])
def test_no_document_is_deleted_unless_drive_gave_the_whole_list(app, drive, trouble):
    drive.put("Leave.pdf")
    _connect()
    if trouble == "unshared":
        drive.status = 404
    elif trouble == "outage":
        drive.status = 503
    elif trouble == "code removed":
        drive.description = ""
    else:
        drive.files.clear()
        drive.is_incomplete = trouble == "incomplete"
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert _files(app) == {"Leave.pdf": b"ten days"}
    assert _folder()["error"]


def test_files_that_cannot_be_kept_are_listed_and_do_not_stop_the_rest(app, drive, monkeypatch):
    monkeypatch.setattr(sync, "MAX_FILE_SIZE_BYTES", 10)
    drive.put("Budget.xlsx", b"x", "application/vnd.ms-excel")
    drive.put("Big.pdf", b"x" * 11)
    drive.put("Empty.pdf", b"")
    drive.put("Broken.pdf", b"broken")
    drive.put("Copy.pdf", b"same")
    drive.put("Copy 2.pdf", b"same")
    drive.broken = {"id-Broken.pdf"}
    _connect()
    assert _files(app) == {"Copy.pdf": b"same"}
    assert {p["filename"] for p in _folder()["problems"]} == {
        "Budget.xlsx", "Big.pdf", "Empty.pdf", "Broken.pdf", "Copy 2.pdf",
    }

    drive.broken.clear()
    del drive.files["id-Copy.pdf"]
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert _files(app) == {"Broken.pdf": b"broken", "Copy 2.pdf": b"same"}


def test_an_interrupted_sync_continues_without_duplicates(app, drive, sessions, monkeypatch):
    drive.put("Leave.pdf")
    real = sync.create_document

    def stored_then_killed(*args, **kwargs):
        real(*args, **kwargs)
        raise RuntimeError("the server stopped")

    monkeypatch.setattr(sync, "create_document", stored_then_killed)
    _connect()
    assert "tried again" in _folder()["error"]
    monkeypatch.setattr(sync, "create_document", real)
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert len(documents._keys(app)) == 2  # one file and its sidecar
    assert (_folder()["document_count"], _folder()["error"]) == (1, None)


def test_a_failed_delete_is_tried_again(app, drive, monkeypatch):
    drive.put("Leave.pdf")
    drive.put("Other.pdf", b"other")
    _connect()
    del drive.files["id-Leave.pdf"]
    real = document_version_service.delete_document_files

    def fail(*_):
        raise documents.ClientError({"Error": {"Code": "SlowDown"}}, "DeleteObject")

    monkeypatch.setattr(document_version_service, "delete_document_files", fail)
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert "Leave.pdf" in _files(app)
    monkeypatch.setattr(document_version_service, "delete_document_files", real)
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert set(_files(app)) == {"Other.pdf"}


def test_new_documents_are_shared_with_the_chosen_groups(app, drive, monkeypatch):
    monkeypatch.setattr(sync.group_service, "list_groups", lambda tenant_id: [type("G", (), {"group_id": "group:hr"})])
    assert _connect(group_ids=["group:other"]).status_code == 400
    drive.put("Leave.pdf")
    _connect(group_ids=["group:hr"])
    [sidecar] = [k for k in documents._keys(app) if k.endswith(".metadata.json")]
    assert json.loads(documents._body(app, sidecar))["metadataAttributes"]["shared_with"]["value"] == {
        "type": "STRING_LIST", "stringListValue": ["group:hr"],
    }


def test_disconnecting_keeps_the_documents_and_stops_a_running_sync(app, drive, sessions, monkeypatch):
    drive.put("A.pdf", b"a")
    drive.put("B.pdf", b"b")
    real = sync.create_document

    def store_then_disconnect(*args, **kwargs):
        real(*args, **kwargs)
        assert client.delete(f"/admin/drive-folders/{FOLDER}").status_code == 204

    monkeypatch.setattr(sync, "create_document", store_then_disconnect)
    _connect()
    assert _files(app) == {"A.pdf": b"a"}
    with sessions() as db:
        assert db.scalars(select(DriveFile)).all() == []


def test_changes_are_indexed_until_a_job_covers_them(app, drive, sessions, monkeypatch):
    monkeypatch.setattr(settings, "bedrock_kb_id", "kb")
    jobs = []

    def job(kb_id):
        jobs.append(kb_id)
        if len(jobs) == 1:
            raise BedrockKBError("busy")
        return {"status": "COMPLETE"}

    monkeypatch.setattr(sync, "sync_knowledge_base", job)
    drive.put("Leave.pdf")
    _connect()
    client.post(f"/admin/drive-folders/{FOLDER}/sync")  # nothing new, but the first job failed
    client.post(f"/admin/drive-folders/{FOLDER}/sync")
    assert len(jobs) == 2


def test_only_due_and_unclaimed_folders_are_synced(app, drive, sessions):
    drive.put("Leave.pdf")
    _connect()
    drive.put("Leave.pdf", b"new")

    def set_folder(**values):
        with sessions.begin() as db:
            db.execute(update(DriveFolder).values(**values))

    sync.sync_due_folders()
    assert _files(app) == {"Leave.pdf": b"ten days"}  # synced a moment ago
    set_folder(last_synced_at=sync._now() - timedelta(hours=1), sync_started_at=sync._now())
    sync.sync_due_folders()
    assert _files(app) == {"Leave.pdf": b"ten days"}  # another server is on it
    set_folder(sync_started_at=sync._now() - timedelta(hours=1))
    sync.sync_due_folders()
    assert _files(app) == {"Leave.pdf": b"new"}  # that server stopped


def test_it_is_off_without_a_service_account(app, monkeypatch):
    monkeypatch.setattr(settings, "google_service_account_json", "")
    assert client.get("/admin/drive-folders").json()["enabled"] is False
    assert _connect().status_code == 404


@pytest.mark.parametrize("url, folder_id", [
    (URL, FOLDER),
    (f"https://drive.google.com/drive/u/0/folders/{FOLDER}", FOLDER),
    (f"https://drive.google.com/open?id={FOLDER}", FOLDER),
    (FOLDER, FOLDER),
    ("https://drive.google.com/drive/my-drive", None),
    (f"{FOLDER}' or name contains 'x", None),
])
def test_folder_links(url, folder_id):
    assert google_drive.parse_folder_id(url) == folder_id


@pytest.mark.skipif(not os.getenv("TEST_DATABASE_URL"), reason="needs an empty PostgreSQL in TEST_DATABASE_URL")
def test_one_of_many_servers_takes_a_folder_on_postgres(account, monkeypatch):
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
    monkeypatch.setattr(sync, "get_session_factory", lambda: factory)
    runs = []
    monkeypatch.setattr(sync._FolderSync, "run", lambda self: runs.append(self.folder.folder_id))
    monkeypatch.setattr(sync, "index_changes", lambda: None)
    try:
        with factory.begin() as db:
            for n in range(5):
                db.add(DriveFolder(folder_id=f"f{n}", tenant_id="tenant-a", name="HR", connected_by="boss", group_ids=[]))
        with ThreadPoolExecutor(10) as pool:
            list(pool.map(lambda _: sync.sync_due_folders(), range(10)))
        assert sorted(runs) == [f"f{n}" for n in range(5)]
    finally:
        engine.dispose()
        command.downgrade(config, "base")
