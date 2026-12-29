from __future__ import annotations

from datetime import datetime

from sqlalchemy import JSON, Boolean, DateTime, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.core import utc_now


class EvalCase(Base):
    """An admin's decision about one downvoted answer: a test case, or dismissed.

    A test case keeps everything needed to ask the question again as the same
    person, because the LangSmith trace it came from expires. A dismissed row
    only marks the answer as reviewed and holds none of the conversation.
    """

    __tablename__ = "eval_cases"

    tenant_id: Mapped[str] = mapped_column(String(128), primary_key=True)
    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    question: Mapped[str] = mapped_column(Text, nullable=False, default="")
    history: Mapped[list] = mapped_column(JSON, nullable=False, default=list)
    history_summary: Mapped[str] = mapped_column(Text, nullable=False, default="")
    document_key: Mapped[str | None] = mapped_column(Text, nullable=True)
    asked_by: Mapped[str] = mapped_column(String(128), nullable=False, default="")
    asked_as_admin: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    answerable: Mapped[bool] = mapped_column(Boolean, nullable=False, default=True)
    expected_answer: Mapped[str] = mapped_column(Text, nullable=False, default="")
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
