from datetime import datetime

from pydantic import BaseModel, Field


class ConnectFolderRequest(BaseModel):
    url: str = Field(max_length=500)
    group_ids: list[str] = Field(default=[], max_length=100)


class DriveProblem(BaseModel):
    filename: str
    reason: str


class DriveFolderView(BaseModel):
    folder_id: str
    name: str
    is_syncing: bool
    last_synced_at: datetime | None
    error: str | None
    document_count: int
    problems: list[DriveProblem]


class DriveFoldersResponse(BaseModel):
    enabled: bool
    # What an admin needs to connect a folder: who to share it with, and what to write in its description.
    account_email: str = ""
    code: str = ""
    folders: list[DriveFolderView] = []
