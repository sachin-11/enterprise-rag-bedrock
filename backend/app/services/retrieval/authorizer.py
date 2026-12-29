"""Post-retrieval authorization before evidence reaches the answer model."""

from __future__ import annotations

import json
import logging
import threading
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
from typing import Protocol, TypeVar
from urllib.parse import quote, unquote, urlsplit

from app.core.aws_clients import S3_MAX_CONNECTIONS, get_s3_client
from app.core.config import settings
from app.models.context import RequestContext
from app.services.group_service import access_ids

logger = logging.getLogger(__name__)

# Shared by all requests, so load can't grow the thread count without limit.
_acl_reads = ThreadPoolExecutor(max_workers=S3_MAX_CONNECTIONS, thread_name_prefix="acl-read")
_client_lock = threading.Lock()


class MetadataResult(Protocol):
    metadata: dict
    chunk_id: str
    s3_uri: str


ResultT = TypeVar("ResultT", bound=MetadataResult)


def _member_access(context: RequestContext) -> frozenset[str]:
    """Admins don't need it: they may read every document in their tenant."""
    return frozenset() if context.is_admin else access_ids(context)


def filter_authorized_results(results: list[ResultT], context: RequestContext) -> list[ResultT]:
    """Discard chunks without verified tenant and document access metadata.

    Admins may read all documents in their tenant. Members may read only
    documents they uploaded or documents shared with them or one of their groups.
    Unknown or malformed metadata fails closed.
    """
    authorized: list[ResultT] = []
    allowed = _member_access(context)
    for result in results:
        metadata = result.metadata
        reason: str | None = None
        if not isinstance(metadata, dict) or metadata.get("tenant_id") != context.tenant_id:
            reason = "missing_or_mismatched_tenant"
        elif not context.is_admin:
            shared_with = metadata.get("shared_with", [])
            if not isinstance(shared_with, list) or not all(isinstance(user, str) for user in shared_with):
                reason = "malformed_document_acl"
            elif metadata.get("uploaded_by") != context.user_id and allowed.isdisjoint(shared_with):
                reason = "document_access_denied"
        if reason:
            logger.warning(
                "retrieval_chunk_denied tenant=%s user=%s correlation=%s chunk=%s reason=%s",
                context.tenant_id,
                context.user_id,
                context.correlation_id,
                result.chunk_id,
                reason,
            )
            continue
        authorized.append(result)
    return authorized


def _sidecar_key(s3_uri: str, tenant_id: str) -> str | None:
    parsed = urlsplit(s3_uri)
    # A managed Knowledge Base reports sources as virtual-hosted HTTPS URLs, other
    # KB types as s3:// URIs. Exact hosts only, so another bucket never matches.
    bucket = settings.s3_bucket_name
    allowed_sources = {
        ("s3", bucket),
        ("https", f"{bucket}.s3.amazonaws.com"),
        ("https", f"{bucket}.s3.{settings.aws_region}.amazonaws.com"),
    }
    if not bucket or (parsed.scheme, parsed.netloc) not in allowed_sources or parsed.query or parsed.fragment:
        return None
    key = unquote(parsed.path.lstrip("/"))
    parts = key.split("/")
    if len(parts) < 3 or parts[0] != tenant_id or any(part in ("", ".", "..") for part in parts):
        return None
    if key.endswith(".metadata.json"):
        return None
    return f"{key}.metadata.json"


def source_document_id(s3_uri: str, tenant_id: str) -> str | None:
    """The ID in "{tenant_id}/{document_id}/{filename}", or None for any other location."""
    sidecar_key = _sidecar_key(s3_uri, tenant_id)
    return sidecar_key.split("/")[1] if sidecar_key else None


def _current_acl(sidecar_key: str) -> dict:
    with _client_lock:  # boto3 clients are thread-safe to use, but not to create
        client = get_s3_client()
    response = client.get_object(Bucket=settings.s3_bucket_name, Key=sidecar_key)
    body = json.loads(response["Body"].read())
    attrs = body["metadataAttributes"]
    return {
        "tenant_id": attrs["tenant_id"]["value"]["stringValue"],
        "uploaded_by": attrs.get("uploaded_by", {}).get("value", {}).get("stringValue"),
        "shared_with": attrs.get("shared_with", {}).get("value", {}).get("stringListValue", []),
    }


def _read_acl(sidecar_key: str, context: RequestContext) -> dict | None:
    """None if it can't be read, which denies access."""
    try:
        return _current_acl(sidecar_key)
    except Exception:
        logger.exception(
            "retrieval_acl_read_failed tenant=%s correlation=%s key=%s",
            context.tenant_id,
            context.correlation_id,
            sidecar_key,
        )
        return None


def filter_current_document_acl(results: list[ResultT], context: RequestContext) -> list[ResultT]:
    """Recheck S3 source metadata so a revoked share takes effect before KB sync."""
    authorized: list[ResultT] = []
    allowed = _member_access(context)
    sidecar_keys = [_sidecar_key(result.s3_uri, context.tenant_id) for result in results]
    unique_keys = list(dict.fromkeys(key for key in sidecar_keys if key is not None))
    acl_by_key = dict(zip(unique_keys, _acl_reads.map(lambda key: _read_acl(key, context), unique_keys)))
    for result, sidecar_key in zip(results, sidecar_keys):
        reason: str | None = None
        if sidecar_key is None:
            reason = "invalid_source_uri"
        else:
            acl = acl_by_key[sidecar_key]
            if acl is None or acl.get("tenant_id") != context.tenant_id:
                reason = "missing_or_mismatched_current_acl"
            elif not context.is_admin:
                shared_with = acl.get("shared_with")
                if not isinstance(shared_with, list) or not all(isinstance(user, str) for user in shared_with):
                    reason = "malformed_current_acl"
                elif acl.get("uploaded_by") != context.user_id and allowed.isdisjoint(shared_with):
                    reason = "current_document_access_denied"
        if reason:
            logger.warning(
                "retrieval_chunk_denied tenant=%s user=%s correlation=%s chunk=%s reason=%s",
                context.tenant_id,
                context.user_id,
                context.correlation_id,
                result.chunk_id,
                reason,
            )
            continue
        authorized.append(result)
    return authorized


@dataclass
class _WholeDocument:
    chunk_id: str
    s3_uri: str
    metadata: dict = field(default_factory=dict)


def can_read_document(document_key: str, context: RequestContext) -> bool:
    """The check that chunks get, for a whole file. Unreadable or malformed metadata denies."""
    document = _WholeDocument(chunk_id=document_key, s3_uri=f"s3://{settings.s3_bucket_name}/{quote(document_key)}")
    return bool(filter_current_document_acl([document], context))
