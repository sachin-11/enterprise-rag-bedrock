"""Keeps an organization's documents the same as the files in its Google Drive folders.

One service account reads the folders of every organization. So that nobody can
connect a folder that isn't theirs, its description must contain the
organization's code, which only someone who can edit the folder can add.
"""

from __future__ import annotations

import hashlib
import logging
import re
import uuid
from collections import defaultdict
from datetime import datetime, timedelta, timezone

from botocore.exceptions import BotoCoreError, ClientError
from sqlalchemy import delete, func, or_, select, update
from sqlalchemy.exc import IntegrityError

from app.core.aws_clients import get_s3_client
from app.core.config import settings
from app.db.models.drive import DriveFile, DriveFolder
from app.db.session import get_session_factory
from app.models.context import RequestContext
from app.models.drive import DriveFolderView, DriveProblem
from app.services import audit_service, cache_service, document_version_service, google_drive, group_service
from app.services.bedrock_kb_service import BedrockKBError, sync_knowledge_base
from app.services.document_store import (
    CONTENT_HASH_METADATA_KEY,
    MAX_FILE_SIZE_BYTES,
    create_document,
    find_document_key,
    list_tenant_files,
)
from app.services.google_drive import DriveClient, DriveError, DriveItem, DriveNotFoundError

logger = logging.getLogger(__name__)

# A sync refreshes its claim after every file, so one this old belongs to a server that stopped.
ABANDONED_AFTER = timedelta(minutes=10)
_SYNC_ACTOR = "Google Drive sync"


class DriveConnectError(Exception):
    """The folder can't be connected. The message is for the admin."""


class FolderNotFoundError(Exception):
    """This organization has no such connected folder."""


class _Disconnected(Exception):
    """An admin disconnected the folder during its sync."""


def is_enabled() -> bool:
    # A changed file becomes a new version, so versions must be on as well.
    return bool(settings.google_service_account_json and settings.s3_versions_bucket_name)


def tenant_code(tenant_id: str) -> str:
    # Not a secret: writing it in a folder's description is what proves edit access.
    return f"rag-{hashlib.sha256(tenant_id.encode()).hexdigest()[:16]}"


def _read_folder_name(drive: DriveClient, tenant_id: str, folder_id: str) -> str:
    try:
        name, description = drive.folder(folder_id)
    except DriveNotFoundError as exc:
        raise DriveConnectError(
            f"The folder can't be opened. Share it with {google_drive.account_email()} as a viewer."
        ) from exc
    if tenant_code(tenant_id) not in re.findall(r"rag-[0-9a-f]+", description):
        raise DriveConnectError(f"The folder's description must contain {tenant_code(tenant_id)}.")
    return name[:255]


def connect(context: RequestContext, url: str, group_ids: list[str]) -> DriveFolder:
    """Returns the folder, claimed: the caller must pass it to sync_now."""
    folder_id = google_drive.parse_folder_id(url)
    if folder_id is None:
        raise DriveConnectError("This isn't a link to a Google Drive folder.")
    if not {group.group_id for group in group_service.list_groups(context.tenant_id)}.issuperset(group_ids):
        raise DriveConnectError("One of these groups doesn't exist any more. Reload the page.")
    with DriveClient() as drive:
        name = _read_folder_name(drive, context.tenant_id, folder_id)
    folder = DriveFolder(
        folder_id=folder_id,
        tenant_id=context.tenant_id,
        name=name,
        connected_by=context.user_id,
        group_ids=sorted(set(group_ids)),
        sync_started_at=_now(),
    )
    try:
        with get_session_factory().begin() as db:
            db.add(folder)
            db.flush()
            db.expunge(folder)
    except IntegrityError as exc:
        raise DriveConnectError("This folder is already connected.") from exc
    _audit(context, audit_service.ACTION_DRIVE_CONNECTED, name)
    return folder


def disconnect(context: RequestContext, folder_id: str) -> None:
    """Stops syncing. The documents stay, as if they had been uploaded."""
    with get_session_factory().begin() as db:
        folder = _find(db, context.tenant_id, folder_id)
        name = folder.name
        db.execute(delete(DriveFile).where(DriveFile.folder_id == folder_id))
        db.delete(folder)
    _audit(context, audit_service.ACTION_DRIVE_DISCONNECTED, name)


def _find(db, tenant_id: str, folder_id: str) -> DriveFolder:
    folder = db.scalar(
        select(DriveFolder).where(DriveFolder.folder_id == folder_id, DriveFolder.tenant_id == tenant_id)
    )
    if folder is None:
        raise FolderNotFoundError
    return folder


def claim_folder(tenant_id: str, folder_id: str) -> DriveFolder | None:
    """For sync_now. None if the folder is already being synced."""
    with get_session_factory()() as db:
        _find(db, tenant_id, folder_id)
    return _claim(folder_id)


def list_folders(tenant_id: str) -> list[DriveFolderView]:
    with get_session_factory()() as db:
        folders = db.scalars(
            select(DriveFolder).where(DriveFolder.tenant_id == tenant_id).order_by(func.lower(DriveFolder.name))
        ).all()
        files = defaultdict(list)
        for file in db.scalars(
            select(DriveFile).where(DriveFile.folder_id.in_([f.folder_id for f in folders])).order_by(DriveFile.filename)
        ):
            files[file.folder_id].append(file)
        syncing = set(
            db.scalars(
                select(DriveFolder.folder_id).where(
                    DriveFolder.tenant_id == tenant_id, DriveFolder.sync_started_at > _now() - ABANDONED_AFTER
                )
            )
        )
    return [
        DriveFolderView(
            folder_id=folder.folder_id,
            name=folder.name,
            is_syncing=folder.folder_id in syncing,
            last_synced_at=folder.last_synced_at,
            error=folder.error,
            document_count=sum(file.revision is not None for file in files[folder.folder_id]),
            problems=[
                DriveProblem(filename=file.filename, reason=file.problem)
                for file in files[folder.folder_id]
                if file.problem
            ],
        )
        for folder in folders
    ]


def sync_due_folders() -> None:
    """Syncs every folder whose last sync is too long ago. Safe to run on several servers at once."""
    due_before = _now() - timedelta(minutes=settings.drive_sync_interval_minutes)
    is_due = or_(DriveFolder.last_synced_at.is_(None), DriveFolder.last_synced_at < due_before)
    with get_session_factory()() as db:
        folder_ids = db.scalars(select(DriveFolder.folder_id).where(is_due)).all()
    has_synced = False
    for folder_id in folder_ids:
        if folder := _claim(folder_id, is_due):
            _sync(folder)
            has_synced = True
    if has_synced:
        index_changes()


def sync_now(folder: DriveFolder) -> None:
    _sync(folder)
    index_changes()


def _claim(folder_id: str, *conditions) -> DriveFolder | None:
    """None if the folder is already being synced, or no longer meets `conditions`."""
    with get_session_factory().begin() as db:
        claimed = db.execute(
            update(DriveFolder)
            .where(
                DriveFolder.folder_id == folder_id,
                or_(DriveFolder.sync_started_at.is_(None), DriveFolder.sync_started_at < _now() - ABANDONED_AFTER),
                *conditions,
            )
            .values(sync_started_at=_now()),
            execution_options={"synchronize_session": False},
        )
        if claimed.rowcount == 0:
            return None
        folder = db.get(DriveFolder, folder_id)
        db.expunge(folder)
        return folder


def _sync(folder: DriveFolder) -> None:
    folder_id = folder.folder_id
    error = None
    try:
        _FolderSync(folder).run()
    except _Disconnected:
        return
    except (DriveConnectError, DriveError) as exc:
        logger.warning("Drive sync stopped (tenant=%s folder=%s)", folder.tenant_id, folder_id, exc_info=True)
        error = f"{exc} Nothing was changed."
    except Exception:
        logger.exception("Drive sync failed (tenant=%s folder=%s)", folder.tenant_id, folder_id)
        error = "The sync didn't finish. It will be tried again."
    with get_session_factory().begin() as db:
        db.execute(
            update(DriveFolder)
            .where(DriveFolder.folder_id == folder_id)
            .values(sync_started_at=None, last_synced_at=_now(), error=error)
        )


class _FolderSync:
    def __init__(self, folder: DriveFolder) -> None:
        self.folder = folder
        self.tenant_id = folder.tenant_id
        self.counts: dict[str, int] = defaultdict(int)
        self._hashes: set[str] | None = None

    def run(self) -> None:
        with DriveClient() as drive:
            # Every time, so that removing the code or the share stops the sync.
            _read_folder_name(drive, self.tenant_id, self.folder.folder_id)
            items = {item.file_id: item for item in drive.list_folder(self.folder.folder_id)}
            with get_session_factory()() as db:
                known = {
                    file.file_id: file
                    for file in db.scalars(select(DriveFile).where(DriveFile.folder_id == self.folder.folder_id))
                }
            if not items and any(file.document_id for file in known.values()):
                # More likely a mistake than a wish to delete everything.
                raise DriveError("The folder is empty, so its documents were kept. Delete them here if you don't need them.")
            try:
                # First, so that a copy of a removed file can take its place.
                for file_id in known.keys() - items.keys():
                    self._remove(known[file_id])
                for item in items.values():
                    self._sync_file(drive, item, known.get(item.file_id))
            finally:
                self._report()

    def _remove(self, file: DriveFile) -> None:
        try:
            if file.document_id:
                self._save(file, revision=None, changed=True)
                document_version_service.delete_document_files(self.tenant_id, file.document_id)
                self.counts["removed"] += 1
        except (BotoCoreError, ClientError):
            logger.exception("Drive sync couldn't delete a document (tenant=%s)", self.tenant_id)
            return  # its record stays, so the next sync tries again
        with get_session_factory().begin() as db:
            db.execute(
                delete(DriveFile).where(DriveFile.folder_id == file.folder_id, DriveFile.file_id == file.file_id)
            )

    def _sync_file(self, drive: DriveClient, item: DriveItem, known: DriveFile | None) -> None:
        file = known or DriveFile(folder_id=self.folder.folder_id, file_id=item.file_id, filename=item.filename)
        if file.document_id and (file.revision, file.filename, file.problem) == (item.revision, item.filename, None):
            return
        if not item.is_supported:
            return self._save(file, problem="Only PDF, Word (.docx) and Google Docs files are supported.")
        if item.size > MAX_FILE_SIZE_BYTES:
            return self._save(file, problem="Larger than 20 MB.")
        try:
            contents = drive.download(item)
            if not contents:
                return self._save(file, problem="The file is empty.")
            if len(contents) > MAX_FILE_SIZE_BYTES:
                return self._save(file, problem="Larger than 20 MB.")
            content_hash = hashlib.sha256(contents).hexdigest()
            if file.document_id is None:
                if content_hash in self._known_hashes():
                    return self._save(file, problem="The same file is already in your documents.")
                # Recorded before it is stored, so a sync that stops in between is continued, not repeated.
                file.document_id = str(uuid.uuid4())
                self._save(file)
            outcome = self._store(file.document_id, item, contents, content_hash)
            self._known_hashes().add(content_hash)
            self._save(file, revision=item.revision, filename=item.filename, changed=True)
            self.counts[outcome] += 1
        except (DriveError, BotoCoreError, ClientError, document_version_service.VersionConflictError):
            logger.exception("Drive sync couldn't copy a file (tenant=%s file=%s)", self.tenant_id, item.file_id)
            self._save(file, problem="It couldn't be copied. It will be tried again.")

    def _store(self, document_id: str, item: DriveItem, contents: bytes, content_hash: str) -> str:
        current_key = find_document_key(self.tenant_id, document_id)
        if current_key is None:
            create_document(
                self.tenant_id,
                document_id,
                item.filename,
                contents,
                item.content_type,
                content_hash,
                uploaded_by=self.folder.connected_by,
                shared_with=self.folder.group_ids,
            )
            return "added"
        head = get_s3_client().head_object(Bucket=settings.s3_bucket_name, Key=current_key)
        is_same = head.get("Metadata", {}).get(CONTENT_HASH_METADATA_KEY) == content_hash
        if is_same and current_key.endswith(f"/{item.filename}"):
            return "unchanged"
        document_version_service.replace_file(
            self.tenant_id, document_id, item.filename, contents, item.content_type, content_hash
        )
        return "updated"

    def _known_hashes(self) -> set[str]:
        if self._hashes is None:
            s3 = get_s3_client()
            heads = (
                s3.head_object(Bucket=settings.s3_bucket_name, Key=file["Key"])
                for file in list_tenant_files(self.tenant_id)
            )
            self._hashes = {head.get("Metadata", {}).get(CONTENT_HASH_METADATA_KEY, "") for head in heads}
        return self._hashes

    def _save(self, file: DriveFile, problem: str | None = None, changed: bool = False, **values) -> None:
        """Records the file and refreshes this sync's claim on the folder."""
        for name, value in {**values, "problem": problem}.items():
            setattr(file, name, value)
        claim = {"sync_started_at": _now()} | ({"unindexed_since": _now()} if changed else {})
        with get_session_factory().begin() as db:
            refreshed = db.execute(
                update(DriveFolder).where(DriveFolder.folder_id == self.folder.folder_id).values(**claim)
            )
            if refreshed.rowcount == 0:
                raise _Disconnected
            db.merge(file)

    def _report(self) -> None:
        changes = [f"{self.counts[kind]} {kind}" for kind in ("added", "updated", "removed") if self.counts[kind]]
        if not changes:
            return
        cache_service.invalidate_tenant(self.tenant_id)
        audit_service.log_event(
            self.tenant_id,
            audit_service.SYSTEM_ACTOR_USER_ID,
            _SYNC_ACTOR,
            audit_service.ACTION_DRIVE_SYNCED,
            self.folder.name,
            ", ".join(changes),
        )


def index_changes() -> None:
    """Makes synced documents searchable. If it fails, the next sync tries again."""
    changed = select(DriveFolder.folder_id, DriveFolder.unindexed_since).where(DriveFolder.unindexed_since.is_not(None))
    with get_session_factory()() as db:
        pending = db.execute(changed).all()
    if not pending or not settings.bedrock_kb_id:
        return
    try:
        result = sync_knowledge_base(settings.bedrock_kb_id)
    except BedrockKBError:
        logger.exception("Indexing after a Drive sync didn't finish")
        return
    if result["status"] == "FAILED":
        logger.error("Indexing after a Drive sync failed: %s", result["failure_reasons"])
        return
    with get_session_factory().begin() as db:
        for folder_id, unindexed_since in pending:
            # A change made while the job ran has a later time, and still needs a job.
            db.execute(
                update(DriveFolder)
                .where(DriveFolder.folder_id == folder_id, DriveFolder.unindexed_since == unindexed_since)
                .values(unindexed_since=None)
            )


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _audit(context: RequestContext, action: str, name: str) -> None:
    audit_service.log_event(
        context.tenant_id,
        context.user_id,
        str(context.email),
        action,
        target=name,
        correlation_id=context.correlation_id,
    )
