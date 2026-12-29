from datetime import datetime
from typing import Literal

from pydantic import BaseModel, Field, computed_field, field_validator

from app.models.chat import SourceCitation, is_not_found
from app.models.ticket import drafted_ticket_id


class MessageRecord(BaseModel):
    role: Literal["user", "assistant"]
    content: str
    sources: list[SourceCitation] = Field(default_factory=list)
    created_at: datetime
    # The LangSmith trace id for this answer — set on assistant messages only,
    # lets the frontend attach 👍/👎 feedback to the right run even after a
    # reload (see app/services/feedback_service.py).
    run_id: str | None = None

    @computed_field
    @property
    def not_found(self) -> bool:
        return self.role == "assistant" and is_not_found(self.content)

    @computed_field
    @property
    def ticket_id(self) -> str | None:
        """The ticket this reply drafted, so a reopened chat shows it again."""
        return drafted_ticket_id(self.content) if self.role == "assistant" else None


class ConversationSummary(BaseModel):
    conversation_id: str
    title: str
    created_at: datetime
    updated_at: datetime


class ConversationDetail(ConversationSummary):
    messages: list[MessageRecord]


class RenameConversationRequest(BaseModel):
    title: str = Field(max_length=100)

    @field_validator("title")
    @classmethod
    def _clean(cls, value: str) -> str:
        value = " ".join(value.split())
        if not value:
            raise ValueError("Title can't be empty")
        return value


class ConversationListResponse(BaseModel):
    conversations: list[ConversationSummary]
