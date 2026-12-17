"""SQLAlchemy repository for activity records in the existing database."""

from __future__ import annotations

import os
from datetime import timezone
from typing import Protocol

from sqlalchemy import Engine, create_engine, select
from sqlalchemy.engine import make_url
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.database.models.activity_record import ActivityRecordRow
from app.monitoring.activity_analyzer.models import ActivityRecord


class ActivityPersistenceError(RuntimeError):
    """Raised when an activity record could not be persisted or loaded."""


class ActivityRecordRepository(Protocol):
    def save(self, record: ActivityRecord) -> ActivityRecord:
        """Insert or update one activity record."""

    def get_latest_active(self) -> ActivityRecord | None:
        """Return the most recently observed activity that has not ended."""


class SQLAlchemyActivityRecordRepository:
    """Store activity sessions alongside existing screen-observation tables."""

    def __init__(
        self,
        database_url: str | None = None,
        *,
        engine: Engine | None = None,
        create_schema: bool = False,
    ) -> None:
        if engine is None:
            if not database_url or not database_url.strip():
                raise ValueError("database_url must not be empty")
            url = make_url(database_url)
            if url.get_backend_name() != "postgresql":
                raise ValueError("Activity records use the configured PostgreSQL database")
            if url.drivername == "postgresql":
                url = url.set(drivername="postgresql+psycopg")
            engine = create_engine(url, pool_pre_ping=True)
        self.engine = engine
        if create_schema:
            self.create_schema()

    @classmethod
    def from_environment(
        cls,
        *,
        create_schema: bool = True,
    ) -> "SQLAlchemyActivityRecordRepository":
        database_url = os.environ.get("DATABASE_URL")
        if not database_url:
            raise ValueError("DATABASE_URL is required to enable Activity Analyzer storage")
        return cls(database_url, create_schema=create_schema)

    def create_schema(self) -> None:
        try:
            ActivityRecordRow.__table__.create(self.engine, checkfirst=True)
        except SQLAlchemyError as exc:
            raise ActivityPersistenceError("Could not initialize activity record schema") from exc

    def save(self, record: ActivityRecord) -> ActivityRecord:
        try:
            with Session(self.engine) as session:
                row = session.get(ActivityRecordRow, record.id)
                if row is None:
                    row = ActivityRecordRow(id=record.id)
                    session.add(row)
                self._copy_to_row(record, row)
                session.commit()
        except SQLAlchemyError as exc:
            raise ActivityPersistenceError("Could not save an activity record") from exc
        return record

    def get_latest_active(self) -> ActivityRecord | None:
        try:
            with Session(self.engine) as session:
                row = session.scalar(
                    select(ActivityRecordRow)
                    .where(ActivityRecordRow.ended_at.is_(None))
                    .order_by(ActivityRecordRow.last_observed_at.desc())
                    .limit(1)
                )
                return self._to_model(row) if row is not None else None
        except SQLAlchemyError as exc:
            raise ActivityPersistenceError("Could not load the active activity record") from exc

    def list_recent(self, *, limit: int = 100) -> list[ActivityRecord]:
        if limit <= 0:
            raise ValueError("limit must be greater than zero")
        try:
            with Session(self.engine) as session:
                rows = session.scalars(
                    select(ActivityRecordRow)
                    .order_by(ActivityRecordRow.started_at.desc())
                    .limit(limit)
                ).all()
                return [self._to_model(row) for row in rows]
        except SQLAlchemyError as exc:
            raise ActivityPersistenceError("Could not list activity records") from exc

    def close(self) -> None:
        self.engine.dispose()

    @staticmethod
    def _copy_to_row(record: ActivityRecord, row: ActivityRecordRow) -> None:
        row.category = record.category
        row.title = record.title
        row.description = record.description
        row.started_at = record.started_at
        row.last_observed_at = record.last_observed_at
        row.ended_at = record.ended_at
        row.duration_seconds = record.duration_seconds
        row.confidence = record.confidence
        row.observation_count = record.observation_count
        row.applications = list(record.applications)
        row.domains = list(record.domains)
        row.sources = list(record.sources)
        row.source_counts = dict(record.source_counts)
        row.evidence = list(record.evidence)
        row.activity_metadata = dict(record.metadata)

    @staticmethod
    def _to_model(row: ActivityRecordRow) -> ActivityRecord:
        def ensure_aware(value):
            if value is not None and value.tzinfo is None:
                return value.replace(tzinfo=timezone.utc)
            return value

        return ActivityRecord.model_validate(
            {
                "id": row.id,
                "category": row.category,
                "title": row.title,
                "description": row.description,
                "started_at": ensure_aware(row.started_at),
                "last_observed_at": ensure_aware(row.last_observed_at),
                "ended_at": ensure_aware(row.ended_at),
                "duration_seconds": row.duration_seconds,
                "confidence": row.confidence,
                "observation_count": row.observation_count,
                "applications": row.applications,
                "domains": row.domains,
                "sources": row.sources,
                "source_counts": row.source_counts,
                "evidence": row.evidence,
                "metadata": row.activity_metadata,
            }
        )


__all__ = [
    "ActivityPersistenceError",
    "ActivityRecordRepository",
    "SQLAlchemyActivityRecordRepository",
]
