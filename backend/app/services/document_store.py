import json
from collections.abc import Collection

from app.core.aws_clients import get_s3_client
from app.core.config import settings
from app.models.document import DocumentMetadata
from app.services.bedrock_kb_service import (
    SHARED_WITH_METADATA_KEY,
    TENANT_ID_METADATA_KEY,
    UPLOADED_BY_METADATA_KEY,
)

CONTENT_HASH_METADATA_KEY = "content-hash"
MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024

_documents: dict[str, DocumentMetadata] = {}


def save_document(metadata: DocumentMetadata) -> None:
    _documents[metadata.document_id] = metadata


def get_document(document_id: str) -> DocumentMetadata | None:
    return _documents.get(document_id)


def delete_document(document_id: str) -> DocumentMetadata | None:
    return _documents.pop(document_id, None)


def document_version(key: str) -> int:
    """Keys are "{tenant}/{document}/{filename}" as uploaded, and
    "{tenant}/{document}/{version}/{filename}" once replaced."""
    parts = key.split("/")
    return int(parts[2]) if len(parts) == 4 and parts[2].isdecimal() else 1


def latest_files(objects: list[dict]) -> list[dict]:
    """The newest file of each document, without sidecars. A replacement can leave the old file for a moment."""
    latest: dict[str, dict] = {}
    for obj in objects:
        key = obj["Key"]
        if key.endswith(".metadata.json"):
            continue
        document = "/".join(key.split("/")[:2])
        if document not in latest or document_version(key) > document_version(latest[document]["Key"]):
            latest[document] = obj
    return list(latest.values())


def find_document_key(tenant_id: str, document_id: str) -> str | None:
    """The S3 key of a document's file (not its sidecar), or None if this tenant has no such document."""
    # The tenant prefix is what keeps a guessed id from finding another tenant's file.
    response = get_s3_client().list_objects_v2(
        Bucket=settings.s3_bucket_name, Prefix=f"{tenant_id}/{document_id}/"
    )
    files = latest_files(response.get("Contents", []))
    return files[0]["Key"] if files else None


def list_tenant_files(tenant_id: str) -> list[dict]:
    """The newest file (not its .metadata.json sidecar) of every document under a tenant's S3 prefix.

    S3 is the durable source of truth for "what documents does this tenant
    have" — the in-memory store above only tracks bookkeeping for the
    separate OpenSearch ingest pipeline and doesn't survive a backend
    restart, so list/delete/dedup must not depend on it.
    """
    paginator = get_s3_client().get_paginator("list_objects_v2")
    files = []
    for page in paginator.paginate(Bucket=settings.s3_bucket_name, Prefix=f"{tenant_id}/"):
        files += page.get("Contents", [])
    return latest_files(files)


def create_document(
    tenant_id: str,
    document_id: str,
    filename: str,
    contents: bytes,
    content_type: str,
    content_hash: str,
    uploaded_by: str,
    shared_with: Collection[str] = (),
) -> str:
    """Stores a new document's file and sidecar. Returns the file's key.

    Bedrock KB reads the sidecar during ingestion and attaches its attributes
    to every chunk of the file, which is what retrieve_from_kb's filter
    matches against. Without tenant_id the filter excludes the document
    entirely (fails closed). Until it is shared, a document is private to its
    uploader and the admins.
    """

    def attribute(value: dict) -> dict:
        return {"value": value, "includeForEmbedding": False}

    attributes = {
        TENANT_ID_METADATA_KEY: attribute({"type": "STRING", "stringValue": tenant_id}),
        UPLOADED_BY_METADATA_KEY: attribute({"type": "STRING", "stringValue": uploaded_by}),
    }
    # Left out rather than written as an empty list: Bedrock KB rejects an empty
    # stringListValue and then fails ingestion of the WHOLE document (seen in
    # the KB's CloudWatch ingestion logs).
    if shared_with:
        attributes[SHARED_WITH_METADATA_KEY] = attribute(
            {"type": "STRING_LIST", "stringListValue": list(shared_with)}
        )
    key = f"{tenant_id}/{document_id}/{filename}"
    s3 = get_s3_client()
    # The sidecar first: a file without one could never be found by search.
    s3.put_object(
        Bucket=settings.s3_bucket_name,
        Key=f"{key}.metadata.json",
        Body=json.dumps({"metadataAttributes": attributes}),
        ContentType="application/json",
    )
    s3.put_object(
        Bucket=settings.s3_bucket_name,
        Key=key,
        Body=contents,
        ContentType=content_type,
        Metadata={CONTENT_HASH_METADATA_KEY: content_hash},
    )
    return key
