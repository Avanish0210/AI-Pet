"""PostgreSQL row for structured screen observations."""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import (
    DateTime,
    Float,
    Index,
    Integer,
    JSON,
    String,
    Text,
    UniqueConstraint,
)
from sqlalchemy.dialects.postgresql import UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database.base import Base


class ScreenObservationRow(Base):
    """Persisted OCR/vision observations, without screenshot pixel data."""

    __tablename__ = "screen_observations"
    __table_args__ = (
        UniqueConstraint(
            "monitor_id",
            "dedupe_bucket",
            "dedupe_fingerprint",
            name="uq_screen_observation_dedupe_window",
        ),
        Index("ix_screen_observations_captured_at", "captured_at"),
        Index("ix_screen_observations_monitor_captured", "monitor_id", "captured_at"),
        Index("ix_screen_observations_screen_type", "screen_type"),
    )

    id: Mapped[uuid.UUID] = mapped_column(UUID(as_uuid=True), primary_key=True)
    monitor_id: Mapped[int] = mapped_column(Integer, nullable=False)
    is_primary: Mapped[bool] = mapped_column(nullable=False)
    captured_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    processed_at: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dedupe_bucket: Mapped[datetime] = mapped_column(DateTime(timezone=True), nullable=False)
    dedupe_fingerprint: Mapped[str] = mapped_column(String(64), nullable=False)
    source_image_hash: Mapped[str] = mapped_column(String(64), nullable=False)
    screen_width: Mapped[int] = mapped_column(Integer, nullable=False)
    screen_height: Mapped[int] = mapped_column(Integer, nullable=False)
    screen_type: Mapped[str | None] = mapped_column(String(40), nullable=True)
    ocr_language: Mapped[str | None] = mapped_column(String(32), nullable=True)
    ocr_engine: Mapped[str | None] = mapped_column(String(80), nullable=True)
    ocr_text: Mapped[str] = mapped_column(Text, nullable=False, default="")
    ocr_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    ocr_data: Mapped[dict[str, object]] = mapped_column(JSON, nullable=False, default=dict)
    vision_summary: Mapped[str | None] = mapped_column(Text, nullable=True)
    vision_context: Mapped[str | None] = mapped_column(Text, nullable=True)
    vision_confidence: Mapped[float | None] = mapped_column(Float, nullable=True)
    vision_model: Mapped[str | None] = mapped_column(String(120), nullable=True)
    vision_elements: Mapped[list[dict[str, object]]] = mapped_column(
        JSON,
        nullable=False,
        default=list,
    )
    capture_metadata: Mapped[dict[str, object]] = mapped_column(
        JSON,
        nullable=False,
        default=dict,
    )
