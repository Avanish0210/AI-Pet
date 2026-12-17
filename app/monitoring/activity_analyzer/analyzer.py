"""Coordinate classification, correlation, and activity-record persistence."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Callable

from app.monitoring.activity_analyzer.classification import ActivityClassifier
from app.monitoring.activity_analyzer.correlation import ActivityCorrelationEngine
from app.monitoring.activity_analyzer.models import ActivityRecord
from app.monitoring.activity_analyzer.repository import (
    ActivityRecordRepository,
    SQLAlchemyActivityRecordRepository,
)
from app.monitoring.models.collected_observation import CollectedObservation

logger = logging.getLogger(__name__)
ActivityHandler = Callable[[ActivityRecord], None]


class ActivityAnalyzer:
    """Turn the common Observation Collector envelope into persisted activities."""

    def __init__(
        self,
        repository: ActivityRecordRepository,
        *,
        classifier: ActivityClassifier | None = None,
        correlation: ActivityCorrelationEngine | None = None,
        session_gap_seconds: float = 300.0,
        on_activity: ActivityHandler | None = None,
        clock: Callable[[], datetime] | None = None,
        restore_active: bool = True,
        owns_repository: bool = False,
    ) -> None:
        self.repository = repository
        self.classifier = classifier or ActivityClassifier()
        self.correlation = correlation or ActivityCorrelationEngine(
            session_gap_seconds=session_gap_seconds,
        )
        self.on_activity = on_activity
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._owns_repository = owns_repository
        self._lock = threading.RLock()
        self._stopped = False
        if restore_active:
            active_record = self.repository.get_latest_active()
            if active_record is not None:
                self.correlation.restore(active_record)

    @classmethod
    def from_environment(
        cls,
        *,
        on_activity: ActivityHandler | None = None,
        session_gap_seconds: float = 300.0,
        create_schema: bool = True,
    ) -> "ActivityAnalyzer":
        repository = SQLAlchemyActivityRecordRepository.from_environment(
            create_schema=create_schema,
        )
        try:
            return cls(
                repository,
                on_activity=on_activity,
                session_gap_seconds=session_gap_seconds,
                owns_repository=True,
            )
        except Exception:
            repository.close()
            raise

    @property
    def current_activity(self) -> ActivityRecord | None:
        return self.correlation.current

    def process_observation(
        self,
        observation: CollectedObservation,
    ) -> ActivityRecord | None:
        """Classify and correlate one collector envelope, saving each record update."""

        if not isinstance(observation, CollectedObservation):
            raise TypeError("ActivityAnalyzer expects a CollectedObservation envelope")
        with self._lock:
            if self._stopped:
                raise RuntimeError("ActivityAnalyzer has been stopped")
            classification = self.classifier.classify(observation)
            if classification is None:
                return None
            update = self.correlation.correlate(
                classification,
                source=observation.source,
                observed_at=observation.observed_at,
            )
            if update.closed is not None:
                self.repository.save(update.closed)
                self._notify(update.closed)
            saved = self.repository.save(update.current)
            self._notify(saved)
            return saved

    def process(self, observation: CollectedObservation) -> ActivityRecord | None:
        """Alias for callback adapters that expose a generic process method."""

        return self.process_observation(observation)

    def stop(self) -> ActivityRecord | None:
        """Finalize and persist the active activity on graceful shutdown."""

        with self._lock:
            if self._stopped:
                return None
            self._stopped = True
            closed = self.correlation.flush(ended_at=self._clock())
            if closed is not None:
                saved = self.repository.save(closed)
                self._notify(saved)
                return saved
            return None

    def close(self) -> None:
        """Finalize the activity and release an internally created repository."""

        self.stop()
        if self._owns_repository:
            close_repository = getattr(self.repository, "close", None)
            if callable(close_repository):
                close_repository()

    def _notify(self, record: ActivityRecord) -> None:
        if self.on_activity is None:
            return
        try:
            self.on_activity(record)
        except Exception:
            logger.exception("Activity record subscriber failed for %s", record.id)


__all__ = ["ActivityAnalyzer", "ActivityHandler"]
