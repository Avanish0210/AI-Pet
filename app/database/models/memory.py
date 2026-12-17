"""SQLAlchemy tables for FocusPaw's long-term memory records."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime, Float, ForeignKey, Index, Integer, JSON, String, Table, Column,
    Text, UniqueConstraint, Uuid,
)
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base

semantic_episode_links = Table(
    "memory_relationships", Base.metadata,
    Column("semantic_memory_id", Uuid(as_uuid=True), ForeignKey("semantic_memories.id", ondelete="CASCADE"), primary_key=True),
    Column("episodic_memory_id", Uuid(as_uuid=True), ForeignKey("episodic_memories.id", ondelete="CASCADE"), primary_key=True),
)
summary_episode_links = Table(
    "summary_memory_relationships", Base.metadata,
    Column("summary_id", Uuid(as_uuid=True), ForeignKey("daily_memory_summaries.id", ondelete="CASCADE"), primary_key=True),
    Column("episodic_memory_id", Uuid(as_uuid=True), ForeignKey("episodic_memories.id", ondelete="CASCADE"), primary_key=True),
)


class EpisodicMemoryRow(Base):
    __tablename__ = "episodic_memories"
    __table_args__ = (
        Index("ix_episodic_memories_started", "started_at"),
        Index("ix_episodic_memories_category_started", "category", "started_at"),
    )
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    activity_id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), ForeignKey("activity_records.id", ondelete="CASCADE"), nullable=False, unique=True)
    description: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(40), nullable=False)
    applications: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    domains: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    project: Mapped[str | None] = mapped_column(String(255))
    started_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    ended_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True))
    duration_seconds: Mapped[float] = mapped_column(Float, nullable=False)
    evidence: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    sources: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class SemanticMemoryRow(Base):
    __tablename__ = "semantic_memories"
    __table_args__ = (UniqueConstraint("memory_key", name="uq_semantic_memory_key"), Index("ix_semantic_memories_category", "category"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    memory_key: Mapped[str] = mapped_column(String(512), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    category: Mapped[str] = mapped_column(String(80), nullable=False)
    confidence: Mapped[float] = mapped_column(Float, nullable=False)
    first_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    last_observed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    occurrence_count: Mapped[int] = mapped_column(Integer, nullable=False, default=1)
    created_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    updated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)


class DailyMemorySummaryRow(Base):
    __tablename__ = "daily_memory_summaries"
    __table_args__ = (UniqueConstraint("period_type", "period_start", name="uq_memory_summary_period"), Index("ix_memory_summary_period", "period_start"))
    id: Mapped[uuid.UUID] = mapped_column(Uuid(as_uuid=True), primary_key=True, default=uuid.uuid4)
    period_type: Mapped[str] = mapped_column(String(12), nullable=False)
    period_start: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    period_end: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    timezone_name: Mapped[str] = mapped_column(String(80), nullable=False)
    content: Mapped[str] = mapped_column(Text, nullable=False)
    memory_ids: Mapped[list[str]] = mapped_column(JSON, nullable=False, default=list)
    source_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    generated_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)

