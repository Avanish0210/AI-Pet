"""Group nearby, same-category observations into activity sessions."""

from __future__ import annotations

import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable

from app.monitoring.activity_analyzer.classification import ActivityClassification
from app.monitoring.activity_analyzer.models import ActivityRecord


@dataclass(frozen=True, slots=True)
class CorrelationUpdate:
    current: ActivityRecord
    closed: ActivityRecord | None = None
    started_new: bool = False


class ActivityCorrelationEngine:
    """Maintain one correlated activity timeline using time and category evidence."""

    def __init__(
        self,
        *,
        session_gap_seconds: float = 300.0,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        if session_gap_seconds <= 0:
            raise ValueError("session_gap_seconds must be greater than zero")
        self.session_gap_seconds = float(session_gap_seconds)
        self._monotonic_clock = monotonic_clock
        self._current: ActivityRecord | None = None
        self._last_monotonic: float | None = None

    @property
    def current(self) -> ActivityRecord | None:
        return self._current

    def restore(self, record: ActivityRecord) -> None:
        """Resume an active persisted activity after a backend restart."""

        self._current = record if record.is_active else None
        self._last_monotonic = self._monotonic_clock() if self._current else None

    def correlate(
        self,
        classification: ActivityClassification,
        *,
        source: str,
        observed_at: datetime,
        monotonic_at: float | None = None,
    ) -> CorrelationUpdate:
        if observed_at.tzinfo is None or observed_at.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")
        now_monotonic = self._monotonic_clock() if monotonic_at is None else monotonic_at
        current = self._current
        closed = None
        starts_new = current is None

        if current is not None:
            wall_gap = (observed_at - current.last_observed_at).total_seconds()
            monotonic_gap = (
                max(0.0, now_monotonic - self._last_monotonic)
                if self._last_monotonic is not None
                else 0.0
            )
            expired = wall_gap > self.session_gap_seconds or monotonic_gap > self.session_gap_seconds
            same_activity = current.category == classification.category
            if expired or not same_activity:
                closed = self._finish(
                    ended_at=(
                        current.last_observed_at
                        if expired and same_activity
                        else max(current.last_observed_at, observed_at)
                    ),
                    monotonic_at=now_monotonic,
                    include_elapsed=not expired,
                )
                starts_new = True
                current = None

        if current is None:
            started_at = classification.session_start_hint or observed_at
            if started_at > observed_at:
                started_at = observed_at
            duration_hint = classification.duration_hint_seconds
            if closed is not None and started_at < closed.ended_at:
                started_at = closed.ended_at
                duration_hint = min(
                    duration_hint,
                    max(0.0, (observed_at - started_at).total_seconds()),
                )
            record = ActivityRecord(
                category=classification.category,
                title=classification.title,
                description=classification.description,
                started_at=started_at,
                last_observed_at=max(started_at, observed_at),
                duration_seconds=duration_hint,
                confidence=classification.confidence,
                observation_count=1,
                applications=list(classification.applications),
                domains=list(classification.domains),
                sources=[source],
                source_counts={source: 1},
                evidence=list(classification.evidence[:100]),
                metadata={"correlation": "same_category_within_time_window"},
            )
            self._current = record
            self._last_monotonic = now_monotonic
            return CorrelationUpdate(current=record, closed=closed, started_new=starts_new)

        monotonic_gap = (
            max(0.0, now_monotonic - self._last_monotonic)
            if self._last_monotonic is not None
            else 0.0
        )
        # Only count observed foreground time while observations remain within the
        # correlation window. Session duration hints can recover longer known spans.
        current.duration_seconds = max(
            current.duration_seconds + monotonic_gap,
            classification.duration_hint_seconds,
        )
        if classification.session_start_hint and classification.session_start_hint < current.started_at:
            current.started_at = classification.session_start_hint
        current.last_observed_at = max(current.last_observed_at, observed_at)
        current.observation_count += 1
        current.confidence = max(current.confidence, classification.confidence)
        self._append_unique(current.applications, classification.applications, 50)
        self._append_unique(current.domains, classification.domains, 100)
        self._append_unique(current.sources, (source,), 3)
        current.source_counts[source] = current.source_counts.get(source, 0) + 1
        self._append_unique(current.evidence, classification.evidence, 100)
        descriptions = list(dict.fromkeys((current.description, classification.description)))
        current.description = "; ".join(descriptions)[:2000]
        self._last_monotonic = now_monotonic
        self._current = current
        return CorrelationUpdate(current=current, closed=closed, started_new=starts_new)

    def flush(
        self,
        *,
        ended_at: datetime | None = None,
        monotonic_at: float | None = None,
    ) -> ActivityRecord | None:
        """Close the current session on orderly shutdown."""

        now = ended_at or datetime.now(timezone.utc)
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("ended_at must be timezone-aware")
        mono = self._monotonic_clock() if monotonic_at is None else monotonic_at
        return self._finish(
            ended_at=now,
            monotonic_at=mono,
            include_elapsed=True,
        )

    def _finish(
        self,
        *,
        ended_at: datetime,
        monotonic_at: float,
        include_elapsed: bool,
    ) -> ActivityRecord | None:
        record = self._current
        if record is None:
            return None
        elapsed = (
            max(0.0, monotonic_at - self._last_monotonic)
            if include_elapsed and self._last_monotonic is not None
            else 0.0
        )
        if elapsed <= self.session_gap_seconds:
            record.duration_seconds += elapsed
        else:
            ended_at = record.last_observed_at
        record.ended_at = max(record.last_observed_at, ended_at)
        self._current = None
        self._last_monotonic = None
        return record

    @staticmethod
    def _append_unique(target: list[str], values, limit: int) -> None:
        for value in values:
            if value and value not in target and len(target) < limit:
                target.append(value)


__all__ = ["ActivityCorrelationEngine", "CorrelationUpdate"]
