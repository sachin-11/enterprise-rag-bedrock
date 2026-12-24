from app.core.aws_clients import get_s3_client
from app.core.config import settings
from app.models.document import DocumentMetadata

_documents: dict[str, DocumentMetadata] = {}


def save_document(metadata: DocumentMetadata) -> None:
    _documents[metadata.document_id] = metadata


def get_document(document_id: str) -> DocumentMetadata | None:
    return _documents.get(document_id)


def delete_document(document_id: str) -> DocumentMetadata | None:
    return _documents.pop(document_id, None)


def find_document_key(tenant_id: str, document_id: str) -> str | None:
    """The S3 key of a document's file (not its sidecar), or None if this tenant has no such document."""
    # The tenant prefix is what keeps a guessed id from finding another tenant's file.
    response = get_s3_client().list_objects_v2(
        Bucket=settings.s3_bucket_name, Prefix=f"{tenant_id}/{document_id}/"
    )
    for obj in response.get("Contents", []):
        if not obj["Key"].endswith(".metadata.json"):
            return obj["Key"]
    return None
