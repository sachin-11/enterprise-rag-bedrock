from __future__ import annotations

from datetime import datetime

from sqlalchemy import DateTime, Index, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base
from app.db.models.core import utc_now


class Ticket(Base):
    """A support ticket, from the assistant's draft to its resolution.

    tenant_id and user_id come from the verified session. They have no foreign
    key to `users`: that table is only filled when conversations are stored in
    PostgreSQL, and tickets must also work while they are in DynamoDB.
    """

    __tablename__ = "tickets"
    __table_args__ = (Index("ix_tickets_tenant_status_created", "tenant_id", "status", "created_at"),)

    ticket_id: Mapped[str] = mapped_column(String(32), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False)
    user_id: Mapped[str] = mapped_column(String(128), nullable=False)
    user_email: Mapped[str] = mapped_column(String(320), nullable=False)
    title: Mapped[str] = mapped_column(String(120), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    status: Mapped[str] = mapped_column(String(16), nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False, default=utc_now)
    draft_expires_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
