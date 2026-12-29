import json
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import boto3
import fitz
import pytest
from botocore.exceptions import ClientError
from moto import mock_aws

import test_chat_endpoint as chat
from app.core.config import settings
from app.services import document_link_service as links
from app.services.retrieval import authorizer

_mock_pipeline = chat._mock_pipeline  # the same autouse stubs
DOC_ID = "11111111-1111-4111-8111-111111111111"
PAGES = [
    "Travel policy overview. This page introduces the policy.",
    "Hotels are reimbursed up to $220 per night. Flights must be booked at least 14 days before departure.",
    "Meals are covered by the expense policy and need receipts.",
]
read_current_acl = authorizer._current_acl  # the imported fixture replaces the original


def _pdf(pages=PAGES):
    document = fitz.open()
    for text in pages:
        document.new_page().insert_textbox(fitz.Rect(50, 50, 400, 700), text)
    return document.tobytes()


@pytest.fixture
def bucket(monkeypatch):
    with mock_aws():
        s3 = boto3.client("s3", region_name="us-east-1")
        s3.create_bucket(Bucket="link-test")
        monkeypatch.setattr(settings, "s3_bucket_name", "link-test")
        monkeypatch.setattr(authorizer, "get_s3_client", lambda: s3)
        monkeypatch.setattr(links, "get_s3_client", lambda: s3)
        monkeypatch.setattr("app.services.document_store.get_s3_client", lambda: s3)
        monkeypatch.setattr(authorizer, "_current_acl", read_current_acl)
        yield s3
    chat.app.dependency_overrides.clear()


def _store(s3, name="Travel policy #1.pdf", body=None, uploaded_by="boss", shared_with=("alice",)):
    key = f"tenant-a/{DOC_ID}/{name}"
    attributes = {
        "tenant_id": {"value": {"type": "STRING", "stringValue": "tenant-a"}},
        "uploaded_by": {"value": {"type": "STRING", "stringValue": uploaded_by}},
    }
    if shared_with:
        attributes["shared_with"] = {"value": {"type": "STRING_LIST", "stringListValue": list(shared_with)}}
    s3.put_object(Bucket="link-test", Key=key, Body=_pdf() if body is None else body, ContentType="text/html")
    s3.put_object(Bucket="link-test", Key=f"{key}.metadata.json", Body=json.dumps({"metadataAttributes": attributes}))


def _open(excerpt="Hotels are reimbursed up to $220 per night.", document_id=DOC_ID):
    return chat.client.post(f"/documents/{document_id}/link", json={"excerpt": excerpt})


def test_a_member_opens_a_shared_document_at_the_cited_page(bucket):
    _store(bucket)
    chat._as_user("tenant-a", user_id="alice")
    body = _open().json()
    assert (body["page"], body["is_download"]) == (2, False)

    url = urlsplit(body["url"])
    query = {name: values[0] for name, values in parse_qs(url.query).items()}
    assert url.fragment == "page=2"
    assert url.netloc == "link-test.s3.us-east-1.amazonaws.com"
    assert query["X-Amz-Expires"] == str(links.LINK_LIFETIME_SECONDS)
    # Not the stored text/html, which would run as a web page.
    assert query["response-content-type"] == "application/pdf"
    assert query["response-content-disposition"] == "inline; filename*=UTF-8''Travel%20policy%20%231.pdf"


@pytest.mark.parametrize(
    "stranger",
    [
        {"tenant_id": "tenant-a", "user_id": "bob"},  # same organization, not shared
        {"tenant_id": "tenant-b", "user_id": "alice"},
        {"tenant_id": "tenant-b", "user_id": "eve", "is_admin": True},
    ],
)
def test_nobody_else_gets_a_link(bucket, stranger):
    _store(bucket)
    chat._as_user(**stranger)
    refused = _open()
    missing = _open(document_id="22222222-2222-4222-8222-222222222222")
    assert refused.status_code == missing.status_code == 404
    assert refused.json() == missing.json()  # doesn't reveal that the document exists


def test_a_revoked_share_takes_effect_at_once(bucket):
    _store(bucket)
    chat._as_user("tenant-a", user_id="alice")
    assert _open().status_code == 200
    _store(bucket, shared_with=())
    assert _open().status_code == 404
    chat._as_user("tenant-a", user_id="boss2", is_admin=True)
    assert _open().status_code == 200


def test_a_document_without_readable_permissions_is_refused(bucket):
    _store(bucket)
    bucket.delete_object(Bucket="link-test", Key=f"tenant-a/{DOC_ID}/Travel policy #1.pdf.metadata.json")
    chat._as_user("tenant-a", user_id="boss", is_admin=True)
    assert _open().status_code == 404


def test_a_word_file_is_downloaded(bucket):
    _store(bucket, name="plan.docx", body=b"docx")
    chat._as_user("tenant-a", user_id="alice")
    body = _open().json()
    assert body["is_download"] and body["page"] is None
    assert "attachment" in body["url"] and "#" not in body["url"]


@pytest.mark.parametrize("body", [b"not a pdf", b""])
def test_a_damaged_pdf_still_opens(bucket, body):
    _store(bucket, body=body)
    chat._as_user("tenant-a", user_id="alice")
    response = _open()
    assert response.status_code == 200
    assert response.json()["page"] is None


def test_an_aws_failure_is_a_plain_message(monkeypatch):
    def fail(*args):
        raise ClientError({"Error": {"Code": "SlowDown", "Message": "arn:secret"}}, "ListObjectsV2")

    monkeypatch.setattr(links, "find_document_key", fail)
    chat._as_user("tenant-a")
    response = _open()
    assert response.status_code == 502
    assert "arn" not in response.text


@pytest.mark.parametrize(
    ("excerpt", "page"),
    [
        ("**Hotels** are reimbursed\nup to $220 per night", 2),  # other formatting and line breaks
        ("Meals are covered by the expense policy and need rec…", 3),  # cut within a word
        ("Travel policy overview.", 1),
        ("Bearings are delivered within six weeks of the order", None),
        ("", None),
        ("…", None),
    ],
)
def test_finding_the_page(excerpt, page):
    assert links.find_page(_pdf(), excerpt) == page


@pytest.mark.parametrize(
    ("uri", "expected"),
    [
        (f"s3://test-bucket/tenant-a/{DOC_ID}/a.pdf", DOC_ID),
        (f"https://test-bucket.s3.amazonaws.com/tenant-a/{DOC_ID}/My%20plan.pdf", DOC_ID),
        (f"s3://test-bucket/tenant-b/{DOC_ID}/a.pdf", None),
        (f"s3://other-bucket/tenant-a/{DOC_ID}/a.pdf", None),
        ("", None),
    ],
)
def test_the_document_id_comes_only_from_the_users_own_files(monkeypatch, uri, expected):
    monkeypatch.setattr(settings, "s3_bucket_name", "test-bucket")
    assert authorizer.source_document_id(uri, "tenant-a") == expected


def test_a_chat_source_names_its_document(monkeypatch):
    monkeypatch.setattr(settings, "s3_bucket_name", "test-bucket")
    monkeypatch.setattr("app.api.chat.create_conversation", lambda *args: SimpleNamespace(conversation_id="c-1"))
    monkeypatch.setattr("app.api.chat.append_message", lambda *args: None)
    monkeypatch.setattr("app.api.chat.touch_conversation", lambda *args: None)
    chat._as_user("tenant-a")
    events = chat._parse_sse(chat.client.post("/chat/query", json={"query": "What was Q1 revenue?"}).text)
    assert next(e["sources"] for e in events if e["type"] == "sources")[0]["document_id"] == "doc-1"
