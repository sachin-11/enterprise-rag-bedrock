"""Document status, indexing, and questions about one document."""

import asyncio
from dataclasses import replace
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace
from urllib.parse import quote

import pytest
from botocore.exceptions import ClientError

import test_chat_endpoint as chat
from app.core.config import settings
from app.services import bedrock_kb_service as kb
from app.services import document_store

_mock_pipeline = chat._mock_pipeline  # the same autouse stubs
DOC_ID = "11111111-1111-4111-8111-111111111111"
NOW = datetime.now(timezone.utc)


def _aws_error(code="AccessDeniedException"):
    return ClientError({"Error": {"Code": code, "Message": "arn:aws:iam::1:user/secret"}}, "Operation")


@pytest.fixture
def files(monkeypatch):
    stored = [{"Key": f"tenant-a/{DOC_ID}/My plan.pdf", "LastModified": NOW - timedelta(days=1)}]
    monkeypatch.setattr("app.api.documents._list_tenant_files", lambda tenant_id: stored)
    chat._as_user("tenant-a", is_admin=True)
    return stored


def _status(monkeypatch, kb_status):
    found = {} if kb_status is None else {f"s3://{settings.s3_bucket_name}/tenant-a/{DOC_ID}/My plan.pdf": kb_status}
    monkeypatch.setattr("app.api.documents.get_document_statuses", lambda kb_id: found)
    return chat.client.get("/documents").json()["documents"][0]["status"]


@pytest.mark.parametrize(
    "kb_status, shown",
    [
        ("INDEXED", "ready"),
        ("PARTIALLY_INDEXED", "ready"),
        ("IN_PROGRESS", "processing"),
        ("TEXT_INDEXED", "processing"),
        ("FAILED", "failed"),
        ("METADATA_UPDATE_FAILED", "failed"),
        ("IGNORED", "failed"),
        (None, "failed"),
    ],
)
def test_status_comes_from_the_knowledge_base(monkeypatch, files, kb_status, shown):
    assert _status(monkeypatch, kb_status) == shown


def test_a_new_file_the_knowledge_base_has_not_seen_is_processing(monkeypatch, files):
    files[0]["LastModified"] = NOW
    assert _status(monkeypatch, None) == "processing"


def test_documents_still_load_without_permission_to_read_statuses(monkeypatch, files):
    def denied(**_):
        raise _aws_error()

    client = SimpleNamespace(
        list_data_sources=lambda **_: {"dataSourceSummaries": [{"dataSourceId": "ds"}]},
        list_knowledge_base_documents=denied,
    )
    monkeypatch.setattr(kb, "get_bedrock_agent_client", lambda: client)
    response = chat.client.get("/documents")
    assert response.status_code == 200
    assert response.json()["documents"][0]["status"] == "uploaded"


def test_statuses_are_read_from_every_page(monkeypatch):
    pages = {
        None: {"documentDetails": [{"identifier": {"s3": {"uri": "s3://b/1"}}, "status": "INDEXED"}], "nextToken": "2"},
        "2": {"documentDetails": [{"identifier": {"s3": {"uri": "s3://b/2"}}, "status": "FAILED"}]},
    }
    client = SimpleNamespace(
        list_data_sources=lambda **_: {"dataSourceSummaries": [{"dataSourceId": "ds"}]},
        list_knowledge_base_documents=lambda **request: pages[request.get("nextToken")],
    )
    monkeypatch.setattr(kb, "get_bedrock_agent_client", lambda: client)
    assert kb.get_document_statuses("kb") == {"s3://b/1": "INDEXED", "s3://b/2": "FAILED"}


def test_aws_details_are_not_shown(monkeypatch):
    def denied(tenant_id):
        raise _aws_error()

    monkeypatch.setattr("app.api.documents._list_tenant_files", denied)
    chat._as_user("tenant-a", is_admin=True)
    response = chat.client.get("/documents")
    assert response.status_code == 502
    assert "arn" not in response.text


# --- upload ---


def test_saving_a_file_does_not_hold_up_other_requests(monkeypatch):
    saved_from = []
    s3 = SimpleNamespace(put_object=lambda **request: saved_from.append((request["Key"], _on_event_loop())))
    monkeypatch.setattr("app.services.document_store.get_s3_client", lambda: s3)
    monkeypatch.setattr("app.api.documents._find_duplicate_by_hash", lambda *_: None)
    monkeypatch.setattr("app.api.documents.audit_service.log_event", lambda *_: None)
    chat._as_user("tenant-a", is_admin=True)
    response = chat.client.post("/documents/upload", files={"file": ("a.pdf", b"%PDF", "application/pdf")})
    assert response.status_code == 201
    key = response.json()["s3_key"]
    assert saved_from == [(f"{key}.metadata.json", False), (key, False)]


def _on_event_loop():
    try:
        asyncio.get_running_loop()
        return True
    except RuntimeError:
        return False


# --- indexing ---


def _sync_result(monkeypatch, status):
    calls = []

    def sync(kb_id, *args):
        calls.append(kb_id)
        return {"ingestion_job_id": "j", "status": status, "statistics": {}, "failure_reasons": ["s3://other-tenant/x"]}

    monkeypatch.setattr("app.api.documents.sync_knowledge_base", sync)
    return calls


def test_members_cannot_start_indexing(monkeypatch):
    calls = _sync_result(monkeypatch, "COMPLETE")
    chat._as_user("tenant-a")
    assert chat.client.post("/documents/sync-kb", json={}).status_code == 403
    assert calls == []


def test_the_caller_cannot_choose_the_knowledge_base(monkeypatch):
    calls = _sync_result(monkeypatch, "COMPLETE")
    chat._as_user("tenant-a", is_admin=True)
    response = chat.client.post("/documents/sync-kb", json={"kb_id": "someone-elses"})
    assert response.json() == {"status": "COMPLETE"}  # nothing about other tenants' files
    assert calls == [settings.bedrock_kb_id]


def test_a_failed_job_is_an_error(monkeypatch):
    _sync_result(monkeypatch, "FAILED")
    chat._as_user("tenant-a", is_admin=True)
    response = chat.client.post("/documents/sync-kb")
    assert response.status_code == 502
    assert "other-tenant" not in response.text


def _job_client(monkeypatch, *start_errors):
    errors = list(start_errors)
    starts = []

    def start_ingestion_job(**_):
        starts.append(1)
        if errors:
            raise errors.pop(0)
        return {"ingestionJob": {"ingestionJobId": "j", "status": "COMPLETE"}}

    monkeypatch.setattr(kb, "get_bedrock_agent_client", lambda: SimpleNamespace(start_ingestion_job=start_ingestion_job))
    return starts


def test_indexing_waits_for_the_running_job(monkeypatch):
    starts = _job_client(monkeypatch, _aws_error("ConflictException"), _aws_error("ConflictException"))
    assert kb.sync_knowledge_base("kb", "ds", poll_interval_seconds=0)["status"] == "COMPLETE"
    assert len(starts) == 3


def test_indexing_stops_waiting_and_does_not_retry_other_errors(monkeypatch):
    _job_client(monkeypatch, _aws_error("ConflictException"))
    with pytest.raises(kb.BedrockKBError):
        kb.sync_knowledge_base("kb", "ds", poll_interval_seconds=0, timeout_seconds=0)
    starts = _job_client(monkeypatch, _aws_error())
    with pytest.raises(kb.BedrockKBError):
        kb.sync_knowledge_base("kb", "ds", poll_interval_seconds=0)
    assert len(starts) == 1


# --- questions about one document ---


def _depth(filter_):
    children = [child for name in ("andAll", "orAll") for child in filter_.get(name, [])]
    return 1 + max(map(_depth, children)) if children else 0


@pytest.mark.parametrize("is_admin", [True, False])
def test_one_document_filter_keeps_the_access_rules(monkeypatch, is_admin):
    seen = []
    client = SimpleNamespace(retrieve=lambda **request: seen.append(request) or {"retrievalResults": []})
    monkeypatch.setattr(kb, "get_bedrock_agent_runtime_client", lambda: client)
    key = "tenant-a/d/My plan (1).pdf"
    kb.retrieve_from_kb("q", "kb", "tenant-a", "user", is_admin, document_key=key)
    sent = seen[0]["retrievalConfiguration"]["managedSearchConfiguration"]["filter"]
    *access, document = sent["andAll"]
    rules = kb._build_retrieval_filter("tenant-a", "user", is_admin)
    assert access == (rules["andAll"] if not is_admin else [rules])
    assert _depth(sent) <= 2  # Bedrock's limit
    assert document["equals"]["value"].endswith("/tenant-a/d/" + quote("My plan (1).pdf"))


@pytest.fixture
def retrieval(monkeypatch):
    """Records which document each search was limited to, and returns a weak match."""
    seen = []

    def retrieve(query, kb_id, tenant_id, user_id, is_admin, top_k, document_key, shared_with_any=()):
        seen.append(document_key)
        return [replace(chat.FAKE_KB["tenant-a"][0], score=0.001)]

    monkeypatch.setattr("app.services.retrieval.gateway.retrieve_from_kb", retrieve)
    listed = []

    def list_objects_v2(Bucket, Prefix):
        listed.append(Prefix)
        found = Prefix == f"tenant-a/{DOC_ID}/"
        return {"Contents": [{"Key": Prefix + "plan.pdf.metadata.json"}, {"Key": Prefix + "plan.pdf"}]} if found else {}

    monkeypatch.setattr(document_store, "get_s3_client", lambda: SimpleNamespace(list_objects_v2=list_objects_v2))
    return seen


def _ask(**body):
    return chat.client.post("/chat/query", json={"query": "Summarize this", **body})


def test_question_about_one_document(monkeypatch, retrieval):
    monkeypatch.setattr("app.services.cache_service.lookup", lambda *a: pytest.fail("cached answers aren't limited"))
    monkeypatch.setattr("app.services.cache_service.store", lambda *a: pytest.fail("would answer unlimited questions"))
    chat._as_user("tenant-a", is_admin=True)
    events = chat._parse_sse(_ask(document_id=DOC_ID).text)
    assert retrieval == [f"tenant-a/{DOC_ID}/plan.pdf"]
    # The weak match still reaches the model: the user chose this document.
    assert not any(event["type"] == "not_found" for event in events)


def test_question_without_a_document_searches_everything(retrieval):
    chat._as_user("tenant-a")
    events = chat._parse_sse(_ask().text)
    assert retrieval == [None]
    assert {"type": "not_found"} in events


def test_another_tenants_document_is_not_found(retrieval):
    chat._as_user("tenant-b", is_admin=True)
    assert _ask(document_id=DOC_ID).status_code == 404
    assert _ask(document_id="../tenant-a").status_code == 422
    assert retrieval == []
