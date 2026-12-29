from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field


class DocumentMetadata(BaseModel):
    document_id: str
    tenant_id: str
    filename: str
    s3_key: str
    content_hash: str
    upload_timestamp: datetime
    status: Literal["uploaded", "ingesting", "ingested", "ingestion_failed"]


class DocumentLinkRequest(BaseModel):
    # The cited text, used to find its page.
    excerpt: str = Field(default="", max_length=1000)


class DocumentLinkResponse(BaseModel):
    url: str
    page: int | None  # None if the file has no pages or the text wasn't found
    is_download: bool  # the browser saves this file instead of showing it


class DocumentUploadResponse(BaseModel):
    document_id: str
    s3_key: str
    status: str
    duplicate: bool = False
    version: int = 1


class DocumentSummary(BaseModel):
    document_id: str
    filename: str
    upload_timestamp: datetime
    # "uploaded" means stored, but its indexing status isn't known.
    status: Literal["uploaded", "processing", "ready", "failed"]
    version: int = 1


class DocumentListResponse(BaseModel):
    documents: list[DocumentSummary]
    can_replace: bool = False


class DocumentVersion(BaseModel):
    version: int
    filename: str
    replaced_at: datetime


class DocumentVersionsResponse(BaseModel):
    current_version: int
    earlier: list[DocumentVersion]  # newest first


class DocumentDeleteResponse(BaseModel):
    document_id: str
    deleted: bool


class IngestResponse(BaseModel):
    document_id: str
    chunks_indexed: int
    index_name: str


class DocumentSharingResponse(BaseModel):
    document_id: str
    uploaded_by: str
    shared_with: list[str]
    shared_with_groups: list[str] = []


class UpdateSharingRequest(BaseModel):
    user_ids: list[str]
    group_ids: list[str] | None = None  # None leaves the groups as they are
