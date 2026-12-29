import asyncio
import hashlib
import json
import logging
import uuid
from datetime import datetime, timedelta, timezone
from pathlib import Path

import openai
from botocore.exceptions import BotoCoreError, ClientError
from fastapi import APIRouter, Depends, File, HTTPException, UploadFile, status
from fastapi.concurrency import run_in_threadpool
from opensearchpy.exceptions import OpenSearchException

from app.core.aws_clients import get_s3_client
from app.core.config import settings
from app.core.dependencies import get_request_context, require_admin_context
from app.models.context import RequestContext
from app.models.document import (
    DocumentDeleteResponse,
    DocumentLinkRequest,
    DocumentLinkResponse,
    DocumentListResponse,
    DocumentMetadata,
    DocumentSharingResponse,
    DocumentSummary,
    DocumentUploadResponse,
    DocumentVersion,
    DocumentVersionsResponse,
    IngestResponse,
    UpdateSharingRequest,
)
from app.models.kb_sync import SyncKBResponse
from app.services import audit_service, auth_service, cache_service, document_version_service, group_service
from app.services.bedrock_kb_service import (
    SHARED_WITH_METADATA_KEY,
    TENANT_ID_METADATA_KEY,
    UPLOADED_BY_METADATA_KEY,
    BedrockKBError,
    get_document_statuses,
    sync_knowledge_base,
)
from app.services.document_link_service import create_link, create_version_link
from app.services.document_store import (
    CONTENT_HASH_METADATA_KEY,
    delete_document,
    document_version,
    find_document_key,
    get_document,
    latest_files,
    save_document,
)
from app.services.ingestion_service import DocumentNotFoundError, ingest_document

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/documents", tags=["documents"])

ALLOWED_EXTENSIONS = {".pdf", ".docx"}
MAX_FILE_SIZE_BYTES = 20 * 1024 * 1024
_READ_CHUNK_SIZE = 1024 * 1024

# A file Bedrock doesn't list yet is waiting for its first indexing job. After
# this long, no job is coming on its own.
INDEXING_GRACE_PERIOD = timedelta(minutes=10)
_READY_STATUSES = {"INDEXED", "PARTIALLY_INDEXED", "METADATA_PARTIALLY_INDEXED"}
_FAILED_STATUSES = {"FAILED", "METADATA_UPDATE_FAILED", "IGNORED"}


def _document_status(kb_status: str | None, uploaded_at: datetime) -> str:
    if kb_status in _READY_STATUSES:
        return "ready"
    if kb_status in _FAILED_STATUSES:
        return "failed"
    if kb_status in (None, "NOT_FOUND"):
        is_new = datetime.now(timezone.utc) - uploaded_at < INDEXING_GRACE_PERIOD
        return "processing" if is_new else "failed"
    # Bedrock also reports steps that its API doesn't document, such as TEXT_INDEXED.
    return "processing"


def _load_document_statuses() -> dict[str, str] | None:
    """None when the statuses can't be read; the document list is still useful without them."""
    if not settings.bedrock_kb_id:
        return None
    try:
        return get_document_statuses(settings.bedrock_kb_id)
    except BedrockKBError:
        logger.warning("Document indexing statuses are unavailable", exc_info=True)
        return None


def _aws_failure(message: str, context: RequestContext) -> HTTPException:
    """A 502 with text for the user. AWS errors name internal resources, so they go to the log."""
    logger.error("%s (tenant=%s correlation=%s)", message, context.tenant_id, context.correlation_id, exc_info=True)
    return HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=message)


def _tenant_prefix(tenant_id: str) -> str:
    return f"{tenant_id}/"


def _list_tenant_files(tenant_id: str) -> list[dict]:
    """List the newest file (not its .metadata.json sidecar) of every document under a tenant's S3 prefix.

    S3 is the durable source of truth for "what documents does this tenant
    have" — the in-memory document_store only tracks bookkeeping for the
    separate OpenSearch ingest pipeline and doesn't survive a backend
    restart, so list/delete/dedup must not depend on it.
    """
    s3_client = get_s3_client()
    paginator = s3_client.get_paginator("list_objects_v2")
    files = []
    for page in paginator.paginate(Bucket=settings.s3_bucket_name, Prefix=_tenant_prefix(tenant_id)):
        files += page.get("Contents", [])
    return latest_files(files)


def _parse_document_id_and_filename(tenant_id: str, key: str) -> tuple[str, str] | None:
    # See document_store.document_version for the two forms a key can have.
    rest = key[len(_tenant_prefix(tenant_id)) :]
    document_id, _, filename = rest.partition("/")
    if document_version(key) > 1:
        filename = filename.partition("/")[2]
    return (document_id, filename) if filename else None


def _find_duplicate_by_hash(tenant_id: str, content_hash: str) -> dict | None:
    s3_client = get_s3_client()
    for obj in _list_tenant_files(tenant_id):
        head = s3_client.head_object(Bucket=settings.s3_bucket_name, Key=obj["Key"])
        if head.get("Metadata", {}).get(CONTENT_HASH_METADATA_KEY) == content_hash:
            parsed = _parse_document_id_and_filename(tenant_id, obj["Key"])
            if parsed:
                return {"document_id": parsed[0], "s3_key": obj["Key"]}
    return None


def _get_document_sharing(s3_key: str) -> dict:
    """Reads uploaded_by/shared_with from a document's .metadata.json sidecar.

    The sidecar is the single source of truth (it's what Bedrock KB's
    ingestion crawler actually reads for retrieval filtering — see
    bedrock_kb_service.py) — there's no second copy to keep in sync.
    Documents uploaded before this feature shipped have neither attribute;
    they come back empty, which is the fail-safe (invisible-to-non-admins)
    direction.
    """
    s3_client = get_s3_client()
    obj = s3_client.get_object(Bucket=settings.s3_bucket_name, Key=f"{s3_key}.metadata.json")
    body = json.loads(obj["Body"].read())
    attrs = body.get("metadataAttributes", {})
    uploaded_by = attrs.get(UPLOADED_BY_METADATA_KEY, {}).get("value", {}).get("stringValue", "")
    shared_with = attrs.get(SHARED_WITH_METADATA_KEY, {}).get("value", {}).get("stringListValue", [])
    return {"uploaded_by": uploaded_by, "shared_with": shared_with}


def _set_document_sharing(s3_key: str, access_ids: list[str]) -> dict:
    """Rewrites a document's shared_with list (user and group IDs) in its
    sidecar. Callers must trigger a background KB resync afterward — Bedrock KB only re-reads
    sidecar metadata during an ingestion job, not live.
    """
    s3_client = get_s3_client()
    sidecar_key = f"{s3_key}.metadata.json"
    obj = s3_client.get_object(Bucket=settings.s3_bucket_name, Key=sidecar_key)
    body = json.loads(obj["Body"].read())
    attrs = body.setdefault("metadataAttributes", {})
    uploaded_by = attrs.get(UPLOADED_BY_METADATA_KEY, {}).get("value", {}).get("stringValue", "")
    if access_ids:
        attrs[SHARED_WITH_METADATA_KEY] = {
            "value": {"type": "STRING_LIST", "stringListValue": access_ids},
            "includeForEmbedding": False,
        }
    else:
        # Bedrock KB rejects a STRING_LIST attribute with an empty
        # stringListValue (fails ingestion for the whole document, not just
        # this attribute) — "shared with no one" must be represented by
        # omitting the key entirely, same as at upload time.
        attrs.pop(SHARED_WITH_METADATA_KEY, None)
    s3_client.put_object(
        Bucket=settings.s3_bucket_name,
        Key=sidecar_key,
        Body=json.dumps(body),
        ContentType="application/json",
    )
    return {"uploaded_by": uploaded_by, "shared_with": access_ids}


def _sharing_response(document_id: str, sharing: dict, group_ids: set[str]) -> DocumentSharingResponse:
    """group_ids: the organization's groups. Deleted ones stay in the sidecar, but give no access."""
    return DocumentSharingResponse(
        document_id=document_id,
        uploaded_by=sharing["uploaded_by"],
        shared_with=[i for i in sharing["shared_with"] if not i.startswith(group_service.GROUP_ID_PREFIX)],
        shared_with_groups=[i for i in sharing["shared_with"] if i in group_ids],
    )


def _group_ids(tenant_id: str) -> set[str]:
    return {group.group_id for group in group_service.list_groups(tenant_id)}


def _filter_files_for_member(context: RequestContext, files: list[dict]) -> list[dict]:
    """Non-admins only see documents they uploaded or that were shared with
    them or one of their groups — reads every file's sidecar once per
    request, which is fine at this app's current scale (same class of tradeoff as the existing
    O(n) head_object loop in _find_duplicate_by_hash above).
    """
    allowed = group_service.access_ids(context)
    visible = []
    for obj in files:
        sharing = _get_document_sharing(obj["Key"])
        if sharing["uploaded_by"] == context.user_id or not allowed.isdisjoint(sharing["shared_with"]):
            visible.append(obj)
    return visible


async def _read_with_limit(file: UploadFile, max_bytes: int) -> bytes:
    chunks: list[bytes] = []
    total = 0
    while True:
        chunk = await file.read(_READ_CHUNK_SIZE)
        if not chunk:
            break
        total += len(chunk)
        if total > max_bytes:
            raise HTTPException(
                status_code=413,
                detail=f"File exceeds maximum allowed size of {max_bytes // (1024 * 1024)}MB",
            )
        chunks.append(chunk)
    return b"".join(chunks)


async def _read_document(file: UploadFile) -> bytes:
    """The contents of a file this app accepts. Raises the error to show otherwise."""
    if not file.filename:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is missing a filename")

    extension = Path(file.filename).suffix.lower()
    if extension not in ALLOWED_EXTENSIONS:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unsupported file type '{extension}'. Allowed types: {', '.join(sorted(ALLOWED_EXTENSIONS))}",
        )

    contents = await _read_with_limit(file, MAX_FILE_SIZE_BYTES)
    if not contents:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Uploaded file is empty")
    return contents


@router.post(
    "/upload",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
)
async def upload_document(
    file: UploadFile = File(...),
    current_user: RequestContext = Depends(require_admin_context),
) -> DocumentUploadResponse:
    tenant_id = current_user.tenant_id
    contents = await _read_document(file)
    content_hash = hashlib.sha256(contents).hexdigest()
    try:
        existing = await run_in_threadpool(_find_duplicate_by_hash, tenant_id, content_hash)
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("The upload couldn't be saved. Please try again.", current_user) from exc
    if existing is not None:
        return DocumentUploadResponse(
            document_id=existing["document_id"],
            s3_key=existing["s3_key"],
            status="uploaded",
            duplicate=True,
        )

    document_id = str(uuid.uuid4())
    s3_key = f"{tenant_id}/{document_id}/{file.filename}"

    s3_client = get_s3_client()
    try:
        # Off the event loop, or saving one file would hold up every other request.
        await run_in_threadpool(
            s3_client.put_object,
            Bucket=settings.s3_bucket_name,
            Key=s3_key,
            Body=contents,
            ContentType=file.content_type or "application/octet-stream",
            Metadata={CONTENT_HASH_METADATA_KEY: content_hash},
        )
        # Bedrock KB reads this sidecar during ingestion and attaches these
        # attributes to every chunk derived from this file — that's what
        # retrieve_from_kb's filter matches against (see
        # bedrock_kb_service.py::_build_retrieval_filter). Without tenant_id,
        # the filter would exclude this document entirely (fails closed).
        # shared_with is OMITTED (not written as an empty list) — a newly
        # uploaded document is private to its uploader (always the admin,
        # since upload is admin-only) until explicitly shared via
        # PUT /documents/{id}/shares. Bedrock KB rejects a STRING_LIST
        # metadata attribute with an empty stringListValue outright
        # ("String list values cannot be empty" — confirmed via the KB's
        # CloudWatch ingestion logs after hitting exactly this), failing
        # ingestion for the WHOLE document, not just that attribute — so an
        # absent key is the only valid way to represent "shared with no one".
        await run_in_threadpool(
            s3_client.put_object,
            Bucket=settings.s3_bucket_name,
            Key=f"{s3_key}.metadata.json",
            Body=json.dumps(
                {
                    "metadataAttributes": {
                        TENANT_ID_METADATA_KEY: {
                            "value": {"type": "STRING", "stringValue": tenant_id},
                            "includeForEmbedding": False,
                        },
                        UPLOADED_BY_METADATA_KEY: {
                            "value": {"type": "STRING", "stringValue": current_user.user_id},
                            "includeForEmbedding": False,
                        },
                    }
                }
            ),
            ContentType="application/json",
        )
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("The upload couldn't be saved. Please try again.", current_user) from exc

    metadata = DocumentMetadata(
        document_id=document_id,
        tenant_id=tenant_id,
        filename=file.filename,
        s3_key=s3_key,
        content_hash=content_hash,
        upload_timestamp=datetime.now(timezone.utc),
        status="uploaded",
    )
    save_document(metadata)

    await run_in_threadpool(
        audit_service.log_event,
        tenant_id,
        current_user.user_id,
        current_user.email,
        audit_service.ACTION_DOCUMENT_UPLOADED,
        file.filename,
    )
    # A new document changes what this tenant's retrieval can return — any
    # cached answer computed before it existed could now be stale/incomplete.
    cache_service.invalidate_tenant(tenant_id)

    return DocumentUploadResponse(document_id=document_id, s3_key=s3_key, status=metadata.status)


@router.get("", response_model=DocumentListResponse, status_code=status.HTTP_200_OK)
async def list_documents_endpoint(current_user: RequestContext = Depends(get_request_context)) -> DocumentListResponse:
    tenant_id = current_user.tenant_id

    def _load() -> list[dict]:
        files = _list_tenant_files(tenant_id)
        if current_user.is_admin:
            return files  # admins see every document in their org, unfiltered
        return _filter_files_for_member(current_user, files)

    try:
        files, statuses = await asyncio.gather(
            run_in_threadpool(_load), run_in_threadpool(_load_document_statuses)
        )
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("Your documents couldn't be loaded. Please try again.", current_user) from exc

    summaries = []
    for obj in files:
        parsed = _parse_document_id_and_filename(tenant_id, obj["Key"])
        if parsed is None:
            continue
        document_id, filename = parsed
        summaries.append(
            DocumentSummary(
                document_id=document_id,
                filename=filename,
                upload_timestamp=obj["LastModified"],
                status="uploaded"
                if statuses is None
                else _document_status(statuses.get(f"s3://{settings.s3_bucket_name}/{obj['Key']}"), obj["LastModified"]),
                version=document_version(obj["Key"]),
            )
        )

    summaries.sort(key=lambda doc: doc.upload_timestamp, reverse=True)
    can_replace = current_user.is_admin and bool(settings.s3_versions_bucket_name)
    return DocumentListResponse(documents=summaries, can_replace=can_replace)


@router.delete(
    "/{document_id}",
    response_model=DocumentDeleteResponse,
    status_code=status.HTTP_200_OK,
)
async def delete_document_endpoint(
    document_id: str,
    current_user: RequestContext = Depends(require_admin_context),
) -> DocumentDeleteResponse:
    tenant_id = current_user.tenant_id

    # Scoping the lookup to the caller's own tenant prefix is what prevents
    # one tenant from deleting another tenant's document_id even if they
    # guess a valid UUID — there's nothing to find outside their own prefix.
    prefix = f"{tenant_id}/{document_id}/"
    s3_client = get_s3_client()
    try:
        response = await run_in_threadpool(s3_client.list_objects_v2, Bucket=settings.s3_bucket_name, Prefix=prefix)
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("The document couldn't be deleted. Please try again.", current_user) from exc

    keys = [obj["Key"] for obj in response.get("Contents", [])]
    if not keys:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No document found with id '{document_id}'")

    try:
        # First, because a document whose files are gone can't be deleted again if this fails.
        await run_in_threadpool(document_version_service.delete_versions, tenant_id, document_id)
        for key in keys:
            s3_client.delete_object(Bucket=settings.s3_bucket_name, Key=key)
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("The document couldn't be deleted. Please try again.", current_user) from exc

    # Best-effort: also clears any bookkeeping left by the separate
    # OpenSearch ingest pipeline (app/services/ingestion_service.py), which
    # is keyed off this same in-memory store. A no-op if it was never there.
    delete_document(document_id)

    primary_key = next((obj["Key"] for obj in latest_files(response["Contents"])), None)
    parsed = _parse_document_id_and_filename(tenant_id, primary_key) if primary_key else None
    await run_in_threadpool(
        audit_service.log_event,
        tenant_id,
        current_user.user_id,
        current_user.email,
        audit_service.ACTION_DOCUMENT_DELETED,
        parsed[1] if parsed else document_id,
    )
    cache_service.invalidate_tenant(tenant_id)

    return DocumentDeleteResponse(document_id=document_id, deleted=True)


def _require_versions() -> None:
    if not settings.s3_versions_bucket_name:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "Replacing documents isn't turned on.")


async def _run_on_version(message: str, context: RequestContext, action, *args):
    try:
        return await run_in_threadpool(action, *args)
    except document_version_service.DocumentNotFoundError as exc:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This document or version doesn't exist any more.") from exc
    except document_version_service.VersionConflictError as exc:
        raise HTTPException(
            status.HTTP_409_CONFLICT, "Someone else is replacing this document. Try again in a few minutes."
        ) from exc
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure(message, context) from exc


async def _replace(
    context: RequestContext, document_id: str, filename: str, contents: bytes, content_type: str, audit_note: str = ""
) -> DocumentUploadResponse:
    tenant_id = context.tenant_id
    content_hash = hashlib.sha256(contents).hexdigest()

    def replace() -> tuple[str, bool]:
        current_key = find_document_key(tenant_id, document_id)
        if current_key is None:
            raise document_version_service.DocumentNotFoundError
        current = get_s3_client().head_object(Bucket=settings.s3_bucket_name, Key=current_key)
        if current.get("Metadata", {}).get(CONTENT_HASH_METADATA_KEY) == content_hash:
            return current_key, True
        new_key = document_version_service.replace_file(
            tenant_id, document_id, filename, contents, content_type, content_hash
        )
        return new_key, False

    key, is_duplicate = await _run_on_version(
        "The new version couldn't be saved. Please try again.", context, replace
    )
    version = document_version(key)
    if not is_duplicate:
        delete_document(document_id)  # the OpenSearch pipeline's record names the old file
        cache_service.invalidate_tenant(tenant_id)
        await run_in_threadpool(
            audit_service.log_event,
            tenant_id,
            context.user_id,
            context.email,
            audit_service.ACTION_DOCUMENT_REPLACED,
            filename,
            f"version {version}{audit_note}",
        )
    return DocumentUploadResponse(
        document_id=document_id, s3_key=key, status="uploaded", duplicate=is_duplicate, version=version
    )


@router.post(
    "/{document_id}/versions",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(_require_versions)],
)
async def upload_new_version(
    document_id: uuid.UUID,
    file: UploadFile = File(...),
    current_user: RequestContext = Depends(require_admin_context),
) -> DocumentUploadResponse:
    """Replaces a document's file. Its ID and sharing stay; duplicate=True means nothing changed."""
    contents = await _read_document(file)
    filename = Path(file.filename).name
    content_type = file.content_type or "application/octet-stream"
    return await _replace(current_user, str(document_id), filename, contents, content_type)


@router.get(
    "/{document_id}/versions", response_model=DocumentVersionsResponse, dependencies=[Depends(_require_versions)]
)
async def list_document_versions(
    document_id: uuid.UUID, current_user: RequestContext = Depends(require_admin_context)
) -> DocumentVersionsResponse:
    current_key, earlier = await _run_on_version(
        "The versions couldn't be loaded. Please try again.",
        current_user,
        document_version_service.list_versions,
        current_user.tenant_id,
        str(document_id),
    )
    return DocumentVersionsResponse(
        current_version=document_version(current_key),
        earlier=[
            DocumentVersion(version=v.version, filename=v.filename, replaced_at=v.replaced_at) for v in earlier
        ],
    )


@router.post(
    "/{document_id}/versions/{version}/restore",
    response_model=DocumentUploadResponse,
    status_code=status.HTTP_201_CREATED,
    dependencies=[Depends(_require_versions)],
)
async def restore_document_version(
    document_id: uuid.UUID, version: int, current_user: RequestContext = Depends(require_admin_context)
) -> DocumentUploadResponse:
    """Makes a copy of an earlier version the newest one, so no version is ever lost."""

    def read() -> tuple[str, bytes, str]:
        archived = document_version_service.find_version(current_user.tenant_id, str(document_id), version)
        return archived.filename, *document_version_service.read_version(archived)

    filename, contents, content_type = await _run_on_version(
        "The version couldn't be restored. Please try again.", current_user, read
    )
    return await _replace(
        current_user, str(document_id), filename, contents, content_type, f", restored from version {version}"
    )


@router.post(
    "/{document_id}/versions/{version}/link",
    response_model=DocumentLinkResponse,
    dependencies=[Depends(_require_versions)],
)
async def create_document_version_link(
    document_id: uuid.UUID, version: int, current_user: RequestContext = Depends(require_admin_context)
) -> DocumentLinkResponse:
    def link() -> DocumentLinkResponse:
        archived = document_version_service.find_version(current_user.tenant_id, str(document_id), version)
        return create_version_link(archived.key)

    return await _run_on_version("The version couldn't be opened. Please try again.", current_user, link)


@router.get(
    "/{document_id}/shares",
    response_model=DocumentSharingResponse,
    status_code=status.HTTP_200_OK,
)
async def get_document_shares(
    document_id: str,
    current_user: RequestContext = Depends(require_admin_context),
) -> DocumentSharingResponse:
    tenant_id = current_user.tenant_id

    s3_key = await run_in_threadpool(find_document_key, tenant_id, document_id)
    if s3_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No document found with id '{document_id}'")

    try:
        sharing = await run_in_threadpool(_get_document_sharing, s3_key)
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("Sharing couldn't be loaded. Please try again.", current_user) from exc

    return _sharing_response(document_id, sharing, await run_in_threadpool(_group_ids, tenant_id))


@router.put(
    "/{document_id}/shares",
    response_model=DocumentSharingResponse,
    status_code=status.HTTP_200_OK,
)
async def update_document_shares(
    document_id: str,
    payload: UpdateSharingRequest,
    current_user: RequestContext = Depends(require_admin_context),
) -> DocumentSharingResponse:
    tenant_id = current_user.tenant_id

    s3_key = await run_in_threadpool(find_document_key, tenant_id, document_id)
    if s3_key is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No document found with id '{document_id}'")

    # Same membership check as suspend_user's _require_org_member — stops an
    # admin from sharing a document with a sub outside their own org.
    try:
        valid_subs = {member.user_id for member in await run_in_threadpool(auth_service.list_org_members, tenant_id)}
    except auth_service.AuthError as exc:
        raise HTTPException(status_code=status.HTTP_502_BAD_GATEWAY, detail=str(exc)) from exc

    unknown = [uid for uid in payload.user_ids if uid not in valid_subs]
    if unknown:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail=f"Unknown user id(s) for this organization: {', '.join(unknown)}",
        )

    known_groups = await run_in_threadpool(_group_ids, tenant_id)
    if not known_groups.issuperset(payload.group_ids or []):
        raise HTTPException(status.HTTP_400_BAD_REQUEST, "One of these groups doesn't exist any more. Reload the page.")

    def save() -> dict:
        group_ids = payload.group_ids
        if group_ids is None:
            current = _get_document_sharing(s3_key)["shared_with"]
            group_ids = [i for i in current if i.startswith(group_service.GROUP_ID_PREFIX)]
        return _set_document_sharing(s3_key, [*payload.user_ids, *group_ids])

    try:
        sharing = await run_in_threadpool(save)
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("Sharing couldn't be saved. Please try again.", current_user) from exc

    response = _sharing_response(document_id, sharing, known_groups)
    parsed = _parse_document_id_and_filename(tenant_id, s3_key)
    await run_in_threadpool(
        audit_service.log_event,
        tenant_id,
        current_user.user_id,
        current_user.email,
        audit_service.ACTION_DOCUMENT_SHARED,
        parsed[1] if parsed else document_id,
        f"shared with {len(response.shared_with)} member(s)"
        + (f" and {len(response.shared_with_groups)} group(s)" if response.shared_with_groups else ""),
    )
    cache_service.invalidate_tenant(tenant_id)

    return response


@router.post(
    "/{document_id}/ingest",
    response_model=IngestResponse,
    status_code=status.HTTP_200_OK,
)
async def ingest_document_endpoint(
    document_id: str,
    current_user: RequestContext = Depends(require_admin_context),
) -> IngestResponse:
    # This endpoint had NO auth check at all until this fix — anyone, logged
    # in or not, could trigger embedding calls (real cost) and an
    # OpenSearch write for any document_id, with no tenant scoping either.
    # Gated to require_admin (consistent with upload/delete/share) and the
    # document's own tenant_id must match the caller's, so an admin still
    # can't trigger ingestion of another tenant's document by guessing its id.
    existing = get_document(document_id)
    if existing is None or existing.tenant_id != current_user.tenant_id:
        # Same detail/status for "doesn't exist" and "exists in another
        # tenant" — a 403 would confirm the id is valid, just not yours.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"No document found with id '{document_id}'")

    try:
        # ingest_document blocks (S3 download, embedding calls, OpenSearch bulk write),
        # so it runs off the event loop.
        result = await run_in_threadpool(ingest_document, document_id)
    except DocumentNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except (ClientError, BotoCoreError, openai.APIError, OpenSearchException) as exc:
        raise _aws_failure("Indexing failed. Please try again.", current_user) from exc

    return IngestResponse(
        document_id=result.document_id,
        chunks_indexed=result.chunks_indexed,
        index_name=result.index_name,
    )


@router.post(
    "/sync-kb",
    response_model=SyncKBResponse,
    status_code=status.HTTP_200_OK,
)
async def sync_kb(
    current_user: RequestContext = Depends(require_admin_context),
) -> SyncKBResponse:
    # No tenant scoping here — a Bedrock KB sync reconciles the whole
    # knowledge base at once, not one tenant's slice of it. Admin only, like
    # everything that needs a sync afterwards (upload, delete, share).
    kb_id = settings.bedrock_kb_id
    if not kb_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="BEDROCK_KB_ID is not configured.",
        )

    try:
        # sync_knowledge_base blocks (it polls with time.sleep), so it runs off the event loop.
        result = await run_in_threadpool(sync_knowledge_base, kb_id)
    except BedrockKBError as exc:
        raise _aws_failure("Indexing didn't finish. Please try again.", current_user) from exc
    if result["status"] == "FAILED":
        logger.error("Ingestion job %s failed: %s", result["ingestion_job_id"], result["failure_reasons"])
        raise _aws_failure("Indexing failed. Please try again.", current_user)

    return SyncKBResponse(status=result["status"])


@router.post("/{document_id}/link", response_model=DocumentLinkResponse, status_code=status.HTTP_200_OK)
async def create_document_link(
    document_id: str,
    payload: DocumentLinkRequest,
    current_user: RequestContext = Depends(get_request_context),
) -> DocumentLinkResponse:
    """A short-lived link to the original file, for members and admins who may read it."""
    try:
        link = await run_in_threadpool(create_link, current_user, document_id, payload.excerpt)
    except (BotoCoreError, ClientError) as exc:
        raise _aws_failure("The document couldn't be opened. Please try again.", current_user) from exc
    if link is None:
        raise HTTPException(status.HTTP_404_NOT_FOUND, "This document isn't available to you any more.")
    return link
