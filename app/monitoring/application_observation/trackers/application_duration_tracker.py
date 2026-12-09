"""Track foreground sessions using monotonic time for duration arithmetic."""

from __future__ import annotations

import time
from collections import defaultdict
from datetime import datetime, timezone
from typing import Callable

from app.monitoring.application_observation.models.application_event import ApplicationSessionEvent
from app.monitoring.application_observation.models.application_info import ApplicationInfo


class ApplicationDurationTracker:
    def __init__(self, *, monotonic_clock: Callable[[], float] = time.monotonic) -> None:
        self._monotonic_clock = monotonic_clock
        self._application: ApplicationInfo | None = None
        self._session_start: datetime | None = None
        self._monotonic_start: float | None = None
        self._cumulative_seconds: dict[str, float] = defaultdict(float)

    @property
    def current_application(self) -> ApplicationInfo | None:
        return self._application

    @property
    def cumulative_usage_seconds(self) -> dict[str, float]:
        totals = dict(self._cumulative_seconds)
        if self._application is not None and self._monotonic_start is not None:
            elapsed = max(0.0, self._monotonic_clock() - self._monotonic_start)
            totals[self._application.application_id] = (
                totals.get(self._application.application_id, 0.0) + elapsed
            )
        return totals

    def observe(
        self,
        application: ApplicationInfo | None,
        *,
        observed_at: datetime | None = None,
        monotonic_at: float | None = None,
    ) -> ApplicationSessionEvent | None:
        now = observed_at or datetime.now(timezone.utc)
        mono = self._monotonic_clock() if monotonic_at is None else monotonic_at
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")

        if self._application is not None and (
            application is None
            or application.application_id != self._application.application_id
        ):
            ended = self._finish(now, mono)
        else:
            ended = None

        if application is not None and self._application is None:
            self._application = application
            self._session_start = now
            self._monotonic_start = mono
        return ended

    def stop(
        self,
        *,
        ended_at: datetime | None = None,
        monotonic_at: float | None = None,
    ) -> ApplicationSessionEvent | None:
        now = ended_at or datetime.now(timezone.utc)
        mono = self._monotonic_clock() if monotonic_at is None else monotonic_at
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("ended_at must be timezone-aware")
        return self._finish(now, mono)

    def _finish(self, ended_at: datetime, monotonic_end: float) -> ApplicationSessionEvent | None:
        application = self._application
        started_at = self._session_start
        monotonic_start = self._monotonic_start
        if application is None or started_at is None or monotonic_start is None:
            return None
        duration = max(0.0, monotonic_end - monotonic_start)
        self._cumulative_seconds[application.application_id] += duration
        event = ApplicationSessionEvent(
            application=application,
            session_start=started_at,
            session_end=ended_at,
            duration_seconds=duration,
        )
        self._application = None
        self._session_start = None
        self._monotonic_start = None
        return event


__all__ = ["ApplicationDurationTracker"]
