"""SQLAlchemy storage model for generated activity sessions."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import DateTime, Float, Index, Integer, JSON, String, Text, Uuid
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ActivityRecordRow(Base):
    __tablename__ = "activity_records"
    __table_args__ = (
        Index("ix_activity_records_started_at", "started_at"),
        Index("ix_activity_records_category_started", "category", "started_at"),
        Index("ix_activity_records_active", "ended_at", "last_observed_at"),
    )

    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    title: Mapped[str] = mapped_column(String(200), nullable=False)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False, default=0)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    observation_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    applications: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    domains: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    sources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    source_counts: Mapped[dict[str, int]] = mapped_column(JSON, nullable=False, default=dict)
    evidence: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    activity_metadata: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
