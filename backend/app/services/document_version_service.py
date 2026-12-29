"""Replacing a document's file while keeping its earlier versions.

Only the newest version is in the documents bucket, because the Knowledge Base
indexes everything there. Earlier ones move to a bucket it can't see.

Every version has its own S3 key. The index still holds the previous text until
the next sync, but once that key's sidecar is gone the access check that runs on
every search (retrieval/authorizer.py) refuses it. So an answer can miss a
document that is being indexed, but it can't quote an outdated one.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import PurePosixPath

from botocore.exceptions import BotoCoreError, ClientError

from app.core.aws_clients import get_s3_client
from app.core.config import settings
from app.services.document_store import CONTENT_HASH_METADATA_KEY, document_version, find_document_key

logger = logging.getLogger(__name__)

# Far longer than a replacement takes, so an archived copy of the current
# version that is this old was left by one that crashed.
ABANDONED_AFTER = timedelta(minutes=10)


class DocumentNotFoundError(Exception):
    """This organization has no such document or version."""


class VersionConflictError(Exception):
    """Someone else is replacing the same document."""


@dataclass
class ArchivedVersion:
    version: int
    filename: str
    replaced_at: datetime
    key: str


def _current_key(tenant_id: str, document_id: str) -> str:
    key = find_document_key(tenant_id, document_id)
    if key is None:
        raise DocumentNotFoundError
    return key


def _archive_objects(tenant_id: str, document_id: str) -> list[dict]:
    pages = get_s3_client().get_paginator("list_objects_v2").paginate(
        Bucket=settings.s3_versions_bucket_name, Prefix=f"{tenant_id}/{document_id}/"
    )
    return [obj for page in pages for obj in page.get("Contents", [])]


def list_versions(tenant_id: str, document_id: str) -> tuple[str, list[ArchivedVersion]]:
    """The current file's key, and the earlier versions, newest first."""
    current_key = _current_key(tenant_id, document_id)
    archived = [
        ArchivedVersion(document_version(o["Key"]), PurePosixPath(o["Key"]).name, o["LastModified"], o["Key"])
        for o in _archive_objects(tenant_id, document_id)
    ]
    # A replacement that is running, or crashed, has already copied the current version.
    earlier = [version for version in archived if version.version < document_version(current_key)]
    return current_key, sorted(earlier, key=lambda version: version.version, reverse=True)


def find_version(tenant_id: str, document_id: str, version: int) -> ArchivedVersion:
    for archived in list_versions(tenant_id, document_id)[1]:
        if archived.version == version:
            return archived
    raise DocumentNotFoundError


def _archive(current_key: str) -> str:
    """Copies the current file to the versions bucket. Of several callers at once, only one succeeds."""
    s3 = get_s3_client()
    tenant_id, document_id, *_, filename = current_key.split("/")
    archive_key = f"{tenant_id}/{document_id}/{document_version(current_key)}/{filename}"
    current = s3.get_object(Bucket=settings.s3_bucket_name, Key=current_key)
    copy = {
        "Bucket": settings.s3_versions_bucket_name,
        "Key": archive_key,
        "Body": current["Body"].read(),
        "ContentType": current["ContentType"],
        "Metadata": current["Metadata"],
    }
    try:
        s3.put_object(**copy, IfNoneMatch="*")
    except ClientError as exc:
        if exc.response["Error"]["Code"] not in ("PreconditionFailed", "ConditionalRequestConflict"):
            raise
        existing = s3.head_object(Bucket=settings.s3_versions_bucket_name, Key=archive_key)
        if datetime.now(timezone.utc) - existing["LastModified"] < ABANDONED_AFTER:
            raise VersionConflictError from exc
        s3.put_object(**copy)
    return archive_key


def replace_file(
    tenant_id: str, document_id: str, filename: str, contents: bytes, content_type: str, content_hash: str
) -> str:
    """Makes `contents` the newest version, shared with the same people. Returns its key.

    If it fails, the document is as it was.
    """
    s3 = get_s3_client()
    bucket = settings.s3_bucket_name
    current_key = _current_key(tenant_id, document_id)
    archive_key = _archive(current_key)
    new_key = f"{tenant_id}/{document_id}/{document_version(current_key) + 1}/{filename}"
    sidecar = None
    try:
        s3.put_object(
            Bucket=bucket,
            Key=new_key,
            Body=contents,
            ContentType=content_type,
            Metadata={CONTENT_HASH_METADATA_KEY: content_hash},
        )
        # Read as late as possible, so sharing changed during the upload is kept.
        sidecar = s3.get_object(Bucket=bucket, Key=f"{current_key}.metadata.json")["Body"].read()
        s3.put_object(
            Bucket=bucket, Key=f"{new_key}.metadata.json", Body=sidecar, ContentType="application/json"
        )
        # From here on, no answer can use the previous version.
        s3.delete_object(Bucket=bucket, Key=f"{current_key}.metadata.json")
    except (BotoCoreError, ClientError):
        _undo(current_key, sidecar, new_key, archive_key)
        raise
    # Without its sidecar the old file can't be found by search, so leaving it behind is harmless.
    _try("delete the replaced file", s3.delete_object, Bucket=bucket, Key=current_key)
    return new_key


def _undo(current_key: str, sidecar: bytes | None, new_key: str, archive_key: str) -> None:
    s3 = get_s3_client()
    bucket = settings.s3_bucket_name
    if sidecar is not None:  # a delete can take effect although its answer was lost
        restored = _try(
            "restore the sidecar",
            s3.put_object,
            Bucket=bucket,
            Key=f"{current_key}.metadata.json",
            Body=sidecar,
            ContentType="application/json",
        )
        if not restored:
            return  # keep the new version rather than leave the document without a usable one
    _try("remove the new sidecar", s3.delete_object, Bucket=bucket, Key=f"{new_key}.metadata.json")
    _try("remove the new file", s3.delete_object, Bucket=bucket, Key=new_key)
    _try("remove the archived copy", s3.delete_object, Bucket=settings.s3_versions_bucket_name, Key=archive_key)


def _try(what: str, action, **request) -> bool:
    try:
        action(**request)
        return True
    except (BotoCoreError, ClientError):
        logger.exception("Replacing a document: couldn't %s (%s)", what, request["Key"])
        return False


def read_version(archived: ArchivedVersion) -> tuple[bytes, str]:
    """(contents, content type)"""
    stored = get_s3_client().get_object(Bucket=settings.s3_versions_bucket_name, Key=archived.key)
    return stored["Body"].read(), stored["ContentType"]


def delete_document_files(tenant_id: str, document_id: str) -> list[dict]:
    """Deletes a document with its earlier versions. Returns the S3 objects it had, if any."""
    s3 = get_s3_client()
    prefix = f"{tenant_id}/{document_id}/"  # the tenant keeps a guessed ID from deleting another tenant's file
    objects = s3.list_objects_v2(Bucket=settings.s3_bucket_name, Prefix=prefix).get("Contents", [])
    # First, because a document whose files are gone can't be deleted again if this fails.
    _delete_versions(tenant_id, document_id)
    for obj in objects:
        s3.delete_object(Bucket=settings.s3_bucket_name, Key=obj["Key"])
    return objects


def _delete_versions(tenant_id: str, document_id: str) -> None:
    if not settings.s3_versions_bucket_name:
        return
    for obj in _archive_objects(tenant_id, document_id):
        get_s3_client().delete_object(Bucket=settings.s3_versions_bucket_name, Key=obj["Key"])
