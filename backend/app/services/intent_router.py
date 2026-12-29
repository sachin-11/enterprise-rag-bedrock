"""Deterministic first-pass request routing.

The router intentionally does not trust an LLM to authorize actions. A later
classifier may suggest a route, but its output must still validate against
``RouteType`` and pass these server-side policy checks.
"""

import re

from app.models.orchestration import RouteType

_GREETING = re.compile(r"^\s*(hi|hello|hey|namaste|thanks|thank you)[!.\s]*$", re.IGNORECASE)
# A keyword alone ("human", "agent", "leave", "balance") says what a message is
# about, not what the user wants done: "human resources policy" and "how do I
# submit a leave request?" are document questions. Each non-RAG route therefore
# needs the shape of a request, and anything unclear falls through to RAG.
_PERSON = r"(?:human(?!\s+resources?\b)|agent|representative|support person|real person|insaan)"
_ESCALATE = re.compile(
    rf"\b(?:talk|speak|chat|connect|transfer|escalate)\b.{{0,20}}\b(?:to|with)\b.{{0,20}}\b{_PERSON}\b"
    rf"|\b(?:need|want|get me)\s+(?:an?\s+)?(?:(?:real|live|human|support)\s+)?{_PERSON}\s*(?:$|[.!?,]|please\b|now\b)"
    r"|\binsaan\s+se\b.{0,20}\bbaat\b",
    re.IGNORECASE,
)
_WRITE_VERB = r"(?:create|raise|submit|book|cancel|update|open(?=\s+an?\b))"
_WRITE_OBJECT = r"(?:ticket|leave|request|case)"
_WRITE_TOOL = re.compile(
    # Imperative at the start of a sentence: "Please cancel my leave".
    r"(?:^|[.!?,;]\s*)(?:please\s+)?"
    r"(?:(?:can|could|will|would) you\s+(?:please\s+)?|i (?:want|need) to\s+|i(?:'d| would) like to\s+)?"
    rf"{_WRITE_VERB}\b(?!\s+on\b).*\b{_WRITE_OBJECT}\b"
    # Hinglish imperative: "meri leave cancel kar do".
    rf"|\b{_WRITE_OBJECT}\b.{{0,20}}\b{_WRITE_VERB}\s+(?:karo|kardo|kar do|kar dijiye|kar dena)\b"
    # "ticket bana do", but not "ticket kaise banao" (a how-to question).
    rf"|\b{_WRITE_OBJECT}\b(?:(?!\bkaise\b).){{0,20}}\b(?:bana|khol)\s*(?:o|do|dijiye|dena)\b",
    re.IGNORECASE,
)
# Which of the write requests is a new ticket, the only one supported so far.
_CREATE_TICKET = re.compile(
    r"\b(?:create|raise|submit|open)\b.{0,40}\bticket\b"
    r"|\bticket\b.{0,20}\b(?:create|raise|submit|bana|khol)",
    re.IGNORECASE,
)
_RECORD = r"(?:balance|ticket status|status of my ticket)"
_READ_TOOL = re.compile(
    # The caller's own record, not the policy about balances in general.
    rf"\b(?:check|show(?: me)?|tell me|what is|what's|how much is)\s+(?:my\b.{{0,20}}\b{_RECORD}|the status of my ticket)\b"
    rf"|^\s*(?:please\s+)?(?:check|show)\s+(?:me\s+)?(?:the\s+)?(?:leave balance|ticket status)\b"
    r"|\bhow much\b.{0,20}\bbalance\b.{0,10}\b(?:do i have|left)\b"
    r"|\b(?:mera|meri|mere)\b.{0,20}\bbalance\b.{0,20}\b(?:kitna|kitni|batao|dikhao|check)\b",
    re.IGNORECASE,
)


def route_request(message: str) -> RouteType:
    text = message.strip()
    if _GREETING.fullmatch(text):
        return RouteType.DIRECT
    if _ESCALATE.search(text):
        return RouteType.ESCALATE
    if _WRITE_TOOL.search(text):
        return RouteType.TOOL_WRITE
    if _READ_TOOL.search(text):
        return RouteType.TOOL_READ
    return RouteType.RAG


def is_new_ticket_request(message: str) -> bool:
    return route_request(message) is RouteType.TOOL_WRITE and _CREATE_TICKET.search(message) is not None
