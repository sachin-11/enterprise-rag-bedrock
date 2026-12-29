from typing import Optional
from uuid import UUID

from pydantic import BaseModel, ConfigDict


# Opens every reply that has no answer in the documents: the whole reply when no
# passage matched, otherwise written by the model (see _ANSWER_SYSTEM_PROMPT).
# Fixed text, so the UI can recognise it and offer an upload.
NOT_FOUND_MESSAGE = "I couldn't find this in your documents."


def is_not_found(answer: str) -> bool:
    return answer.lstrip().replace("\u2019", "'").startswith(NOT_FOUND_MESSAGE)


class ChatQueryRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    query: str
    # Omit to start a new conversation; the server creates one and returns
    # its id. History for an existing conversation is loaded server-side
    # from conversation_store — a client no longer supplies it, so it can't
    # be spoofed or dropped by a buggy/malicious frontend.
    conversation_id: Optional[str] = None
    # Search only this document. Applies to this question, not the conversation.
    document_id: Optional[UUID] = None


class SourceCitation(BaseModel):
    chunk_id: str
    doc_name: str
    excerpt: str
    # Lets the user open the document. None in answers saved before this field existed.
    document_id: Optional[str] = None
    # How a number was calculated from a spreadsheet. The excerpt then says what it was calculated from.
    sql: Optional[str] = None


class FeedbackRequest(BaseModel):
    run_id: str
    is_positive: bool
    comment: Optional[str] = None
