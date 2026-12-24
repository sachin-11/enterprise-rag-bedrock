import io
import json
import logging
import threading

import pytest

from app.models.context import ChannelType, CorrelationMetadata, RequestContext, Role
from app.services.bedrock_kb_service import KBRetrievalResult
from app.services.retrieval.authorizer import _current_acl, _sidecar_key, filter_authorized_results, filter_current_document_acl


def _context(tenant: str, user: str, role: Role = Role.MEMBER) -> RequestContext:
    return RequestContext(
        tenant_id=tenant,
        user_id=user,
        email=f"{user}@example.com",
        role=role,
        channel=ChannelType.WEB,
        correlation=CorrelationMetadata(correlation_id="trace-1"),
    )


def _chunk(chunk_id: str, metadata: dict) -> KBRetrievalResult:
    return KBRetrievalResult(chunk_id, "secret text", 0.9, "document.pdf", metadata)


def test_member_sees_only_owned_or_explicitly_shared_chunks(caplog):
    chunks = [
        _chunk("owned", {"tenant_id": "a", "uploaded_by": "alice"}),
        _chunk("shared", {"tenant_id": "a", "uploaded_by": "bob", "shared_with": ["alice"]}),
        _chunk("private", {"tenant_id": "a", "uploaded_by": "bob"}),
        _chunk("foreign", {"tenant_id": "b", "uploaded_by": "alice"}),
        _chunk("missing", {}),
        _chunk("malformed", {"tenant_id": "a", "shared_with": "alice"}),
    ]

    with caplog.at_level(logging.WARNING):
        authorized = filter_authorized_results(chunks, _context("a", "alice"))

    assert [result.chunk_id for result in authorized] == ["owned", "shared"]
    assert "reason=missing_or_mismatched_tenant" in caplog.text
    assert "reason=malformed_document_acl" in caplog.text
    assert "correlation=trace-1" in caplog.text


def test_admin_still_cannot_read_other_tenant():
    chunks = [
        _chunk("same-tenant", {"tenant_id": "a"}),
        _chunk("other-tenant", {"tenant_id": "b", "uploaded_by": "admin"}),
    ]

    authorized = filter_authorized_results(chunks, _context("a", "admin", Role.ADMIN))

    assert [result.chunk_id for result in authorized] == ["same-tenant"]


def test_current_acl_rejects_missing_uri_and_source_read_failure(monkeypatch):
    monkeypatch.setattr("app.services.retrieval.authorizer.settings.s3_bucket_name", "test-bucket")

    def _failed_read(key):
        raise RuntimeError("S3 unavailable")

    monkeypatch.setattr("app.services.retrieval.authorizer._current_acl", _failed_read)
    chunks = [
        _chunk("missing-uri", {"tenant_id": "a", "uploaded_by": "alice"}),
        KBRetrievalResult(
            "read-failed", "text", 0.9, "doc.pdf",
            {"tenant_id": "a", "uploaded_by": "alice"},
            "s3://test-bucket/a/doc-1/doc.pdf",
        ),
    ]

    assert filter_current_document_acl(chunks, _context("a", "alice")) == []


def test_current_acl_reads_only_the_expected_tenant_sidecar(monkeypatch):
    monkeypatch.setattr("app.services.retrieval.authorizer.settings.s3_bucket_name", "test-bucket")
    calls = []

    class FakeS3:
        def get_object(self, **kwargs):
            calls.append(kwargs)
            body = {
                "metadataAttributes": {
                    "tenant_id": {"value": {"stringValue": "a"}},
                    "uploaded_by": {"value": {"stringValue": "bob"}},
                    "shared_with": {"value": {"stringListValue": ["alice"]}},
                }
            }
            return {"Body": io.BytesIO(json.dumps(body).encode())}

    monkeypatch.setattr("app.services.retrieval.authorizer.get_s3_client", FakeS3)
    allowed = KBRetrievalResult(
        "allowed", "text", 0.9, "doc.pdf", {"tenant_id": "a", "shared_with": ["alice"]},
        "s3://test-bucket/a/doc-1/doc.pdf",
    )
    foreign_uri = KBRetrievalResult(
        "foreign", "text", 0.9, "doc.pdf", {"tenant_id": "a", "shared_with": ["alice"]},
        "s3://test-bucket/b/doc-1/doc.pdf",
    )

    assert filter_current_document_acl([allowed, foreign_uri], _context("a", "alice")) == [allowed]
    assert calls == [{"Bucket": "test-bucket", "Key": "a/doc-1/doc.pdf.metadata.json"}]
    assert _current_acl("a/doc-1/doc.pdf.metadata.json")["shared_with"] == ["alice"]


@pytest.mark.parametrize(
    ("uri", "allowed"),
    [
        ("s3://test-bucket/a/doc-1/my%20doc.pdf", True),
        ("https://test-bucket.s3.amazonaws.com/a/doc-1/my%20doc.pdf", True),  # what the live managed KB returns
        ("https://test-bucket.s3.us-east-1.amazonaws.com/a/doc-1/my%20doc.pdf", True),
        ("http://test-bucket.s3.amazonaws.com/a/doc-1/my%20doc.pdf", False),
        ("https://other-bucket.s3.amazonaws.com/a/doc-1/my%20doc.pdf", False),
        ("https://test-bucket.s3.amazonaws.com.evil.example/a/doc-1/my%20doc.pdf", False),
        ("https://test-bucket.s3.amazonaws.com/b/doc-1/my%20doc.pdf", False),
        ("https://test-bucket.s3.amazonaws.com/a/%2E%2E/b/my%20doc.pdf", False),
        ("https://test-bucket.s3.amazonaws.com/a/doc-1/my%20doc.pdf?versionId=1", False),
    ],
)
def test_sidecar_key_accepts_only_this_bucket_and_tenant(monkeypatch, uri, allowed):
    monkeypatch.setattr("app.services.retrieval.authorizer.settings.s3_bucket_name", "test-bucket")
    monkeypatch.setattr("app.services.retrieval.authorizer.settings.aws_region", "us-east-1")
    assert _sidecar_key(uri, "a") == ("a/doc-1/my doc.pdf.metadata.json" if allowed else None)


def test_acl_reads_run_in_parallel_once_per_document_and_keep_order(monkeypatch):
    monkeypatch.setattr("app.services.retrieval.authorizer.settings.s3_bucket_name", "test-bucket")
    all_started = threading.Barrier(3, timeout=5)  # breaks unless the 3 reads overlap
    reads = []

    def _read(key):
        reads.append(key)
        all_started.wait()
        if "broken" in key:
            raise RuntimeError("S3 unavailable")
        return {"tenant_id": "a", "uploaded_by": "bob" if "private" in key else "alice", "shared_with": []}

    monkeypatch.setattr("app.services.retrieval.authorizer._current_acl", _read)
    chunks = [
        KBRetrievalResult(f"{doc}-{i}", "text", 0.9, "doc.pdf", {}, f"s3://test-bucket/a/{doc}/doc.pdf")
        for i, doc in enumerate(["mine", "private", "broken", "mine"])
    ]

    kept = filter_current_document_acl(chunks, _context("a", "alice"))

    assert [chunk.chunk_id for chunk in kept] == ["mine-0", "mine-3"]
    assert len(reads) == 3
