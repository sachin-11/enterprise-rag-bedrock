from typing import Optional

from pydantic import BaseModel, ConfigDict


# The whole reply when no document passage matched the question. Fixed text, so
# the UI can recognise it and offer an upload.
NOT_FOUND_MESSAGE = "I couldn't find this in your documents."


class ChatQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    # Omit to start a new conversation; the server creates one and returns
    # its id. History for an existing conversation is loaded server-side
    # from conversation_store — a client no longer supplies it, so it can't
    # be spoofed or dropped by a buggy/malicious frontend.
    conversation_id: Optional[str] = None


class SourceCitation(BaseModel):
    chunk_id: str
    doc_name: str
    excerpt: str


class FeedbackRequest(BaseModel):
    run_id: str
    is_positive: bool
    comment: Optional[str] = None
