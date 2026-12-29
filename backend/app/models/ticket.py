import re
from datetime import datetime
from enum import StrEnum

from pydantic import BaseModel

# Opens the reply that offers a draft. Fixed text, so a reloaded chat can show
# the ticket card again (see MessageRecord.ticket_id).
_DRAFT_REPLY = "I've drafted ticket {ticket_id}. Check it below: it's only created when you confirm."
_DRAFT_REPLY_PATTERN = re.compile(
    re.escape(_DRAFT_REPLY).replace(re.escape("{ticket_id}"), r"(TKT-[0-9A-F]{10})")
)


def draft_reply(ticket_id: str) -> str:
    return _DRAFT_REPLY.format(ticket_id=ticket_id)


def drafted_ticket_id(answer: str) -> str | None:
    match = _DRAFT_REPLY_PATTERN.fullmatch(answer)
    return match.group(1) if match else None


class TicketStatus(StrEnum):
    DRAFT = "draft"
    EXPIRED = "expired"  # a draft nobody confirmed in time; never stored
    CANCELLED = "cancelled"
    OPEN = "open"
    RESOLVED = "resolved"


class TicketView(BaseModel):
    ticket_id: str
    title: str
    description: str
    status: TicketStatus
    user_email: str
    created_at: datetime


class TicketListResponse(BaseModel):
    enabled: bool
    tickets: list[TicketView]
