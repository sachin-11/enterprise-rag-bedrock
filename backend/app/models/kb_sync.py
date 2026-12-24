from pydantic import BaseModel


class SyncKBResponse(BaseModel):
    """Only the status: a job covers every organization's files, so its statistics and errors do too."""

    status: str
