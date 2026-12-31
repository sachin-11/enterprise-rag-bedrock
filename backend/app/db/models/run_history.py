from __future__ import annotations

from datetime import datetime

from sqlalchemy import Boolean, DateTime, Float, Index, Integer, String, Text
from sqlalchemy.orm import Mapped, mapped_column

from app.db.base import Base


class RunRecord(Base):
    """What the admin page needs to know about one answered question, copied from its LangSmith trace."""

    __tablename__ = "run_history"
    __table_args__ = (Index("ix_run_history_tenant_start", "tenant_id", "start_time"),)

    run_id: Mapped[str] = mapped_column(String(36), primary_key=True)
    tenant_id: Mapped[str] = mapped_column(String(128), nullable=False)
    user_id: Mapped[str | None] = mapped_column(String(128))
    start_time: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    end_time: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    is_error: Mapped[bool] = mapped_column(Boolean, nullable=False)
    total_cost: Mapped[float] = mapped_column(Float, nullable=False)
    # None if the question was blocked before the cache was checked.
    cache_hit: Mapped[bool | None] = mapped_column(Boolean)
    # The question, only if the documents had no clear answer to it.
    gap_question: Mapped[str | None] = mapped_column(Text)
    rating_count: Mapped[int] = mapped_column(Integer, nullable=False)
    positive_count: Mapped[int] = mapped_column(Integer, nullable=False)


class RunHistorySync(Base):
    """One row: how far run_history has been copied."""

    __tablename__ = "run_history_sync"

    id: Mapped[int] = mapped_column(Integer, primary_key=True, autoincrement=False)
    # Set while a server is syncing, and refreshed as it goes.
    started_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    # None until the first copy is complete.
    synced_through: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    covered_from: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
