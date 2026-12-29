from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, DateTime, ForeignKey, String
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.core import utc_now


class DriveFolder(Base):
    """A Google Drive folder whose files are kept as an organization's documents."""

    __tablename__ = "drive_folders"

    folder_id: Mapped[str] = mapped_column(String(128), primary_key=True)  # Google's ID
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False, index=True)
    name: Mapped[str] = mapped_column(String(255), nullable=False)
    # Its documents belong to the admin who connected it, like ones they upload.
    connected_by: Mapped[str] = mapped_column(String(128), nullable=False)
    # Groups that every new document is shared with.
    group_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    # Set while a server is syncing the folder, and refreshed as it goes.
    sync_started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    last_synced_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    error: Mapped[str | None] = mapped_column(String(500))
    # When a document last changed, until an indexing job has covered it.
    unindexed_since: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))


class DriveFile(Base):
    __tablename__ = "drive_files"

    folder_id: Mapped[str] = mapped_column(
        String(128), ForeignKey("drive_folders.folder_id", ondelete="CASCADE"), primary_key=True
    )
    file_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    filename: Mapped[str] = mapped_column(String(255), nullable=False)
    # None for a file that isn't kept as a document; `problem` says why.
    document_id: Mapped[str | None] = mapped_column(String(64))
    # The content the document has. None until it is stored.
    revision: Mapped[str | None] = mapped_column(String(128))
    problem: Mapped[str | None] = mapped_column(String(255))
