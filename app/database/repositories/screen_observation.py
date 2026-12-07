"""PostgreSQL repository for screen observations."""

from __future__ import annotations

import os
from typing import Any

from sqlalchemy import Engine, create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.exc import IntegrityError, SQLAlchemyError
from sqlalchemy.orm import Session, sessionmaker

from app.database.base import Base
from app.database.models.screen_observation import ScreenObservationRow
from app.monitoring.models.screen_observation import ScreenObservation


class ObservationPersistenceError(RuntimeError):
    """Raised when an observation could not be stored in PostgreSQL."""


class PostgresScreenObservationRepository:
    """Persist validated observations in a PostgreSQL database."""

    def __init__(
        self,
        database_url: str,
        *,
        engine: Engine | None = None,
        create_schema: bool = False,
    ) -> None:
        if not database_url.strip():
            raise ValueError("database_url must not be empty")
        url = make_url(database_url)
        if url.get_backend_name() != "postgresql":
            raise ValueError("Screen observations require a PostgreSQL DATABASE_URL")
        if url.drivername == "postgresql":
            url = url.set(drivername="postgresql+psycopg")

        self.engine = engine or create_engine(url, pool_pre_ping=True)
        self._session_factory = sessionmaker(self.engine, expire_on_commit=False)
        if create_schema:
            self.create_schema()

    @classmethod
    def from_environment(cls, *, create_schema: bool = True) -> "PostgresScreenObservationRepository":
        """Create the repository from ``DATABASE_URL`` without logging secrets."""

        database_url = os.environ.get("DATABASE_URL")
        if not database_url:
            raise ValueError(
                "DATABASE_URL is required to enable PostgreSQL observation storage."
            )
        return cls(database_url, create_schema=create_schema)

    def create_schema(self) -> None:
        """Create missing observation tables for the current initial schema."""

        try:
            Base.metadata.create_all(self.engine)
        except SQLAlchemyError as exc:
            raise ObservationPersistenceError(
                "Could not initialize the PostgreSQL observation schema."
            ) from exc

    def save_if_new(self, observation: ScreenObservation) -> ScreenObservation | None:
        """Insert a record, returning ``None`` when its dedupe key already exists."""

        data = observation.model_dump(mode="json")
        row = ScreenObservationRow(
            id=observation.id,
            monitor_id=observation.monitor_id,
            is_primary=observation.is_primary,
            captured_at=observation.captured_at,
            processed_at=observation.processed_at,
            dedupe_bucket=observation.dedupe_bucket,
            dedupe_fingerprint=observation.dedupe_fingerprint,
            source_image_hash=observation.source_image_hash,
            screen_width=observation.screen_width,
            screen_height=observation.screen_height,
            screen_type=observation.screen_type,
            ocr_language=observation.ocr_language,
            ocr_engine=observation.ocr_engine,
            ocr_text=observation.ocr_text,
            ocr_confidence=observation.ocr_confidence,
            ocr_data={"regions": data["ocr_regions"]},
            vision_summary=observation.vision_summary,
            vision_context=observation.vision_context,
            vision_confidence=observation.vision_confidence,
            vision_model=observation.vision_model,
            vision_elements=data["vision_elements"],
            capture_metadata=data["capture_metadata"],
        )
        try:
            with self._session_factory() as session:
                session.add(row)
                session.commit()
        except IntegrityError as exc:
            constraint_name = getattr(getattr(exc.orig, "diag", None), "constraint_name", None)
            if constraint_name == "uq_screen_observation_dedupe_window":
                return None
            raise ObservationPersistenceError(
                "PostgreSQL rejected a screen observation record."
            ) from exc
        except SQLAlchemyError as exc:
            raise ObservationPersistenceError(
                "Could not save a screen observation to PostgreSQL."
            ) from exc
        return observation

    def close(self) -> None:
        """Release the SQLAlchemy engine pool."""

        self.engine.dispose()
