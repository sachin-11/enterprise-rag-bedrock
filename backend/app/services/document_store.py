from app.core.aws_clients import get_s3_client
from app.core.config import settings
from app.models.document import DocumentMetadata

CONTENT_HASH_METADATA_KEY = "content-hash"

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
