"""Collect typed screen, application, and browser events for downstream analysis."""

from __future__ import annotations

import logging
import threading
from collections import Counter
from dataclasses import asdict, is_dataclass
from datetime import datetime, timezone
from typing import Callable, Iterable

from app.monitoring.application_observation.models.application_event import (
    ApplicationSessionEvent,
    ApplicationSwitchEvent,
    WindowChangeEvent,
)
from app.monitoring.browser_observation.models import (
    BrowserIdentifiedEvent,
    BrowserNavigationEvent,
    BrowserTabSwitchEvent,
    WebsiteUsageSessionEvent,
)
from app.monitoring.models.collected_observation import CollectedObservation
from app.monitoring.models.screen_observation import ScreenObservation

logger = logging.getLogger(__name__)

AnalysisHandler = Callable[[CollectedObservation], None]
CollectedHandler = Callable[[CollectedObservation], None]

_APPLICATION_EVENTS = (
    ApplicationSessionEvent,
    ApplicationSwitchEvent,
    WindowChangeEvent,
)
_BROWSER_EVENTS = (
    BrowserIdentifiedEvent,
    BrowserNavigationEvent,
    BrowserTabSwitchEvent,
    WebsiteUsageSessionEvent,
)


class UnsupportedObservationError(TypeError):
    """Raised when a source submits data outside the structured event contract."""


class ObservationCollector:
    """Normalize observations and synchronously forward them to Activity Analysis.

    This collector is an in-memory boundary, not a repository. Screen records
    continue to be persisted by ``ObservationProcessor``; application/browser
    events are forwarded without creating another storage system.
    """

    def __init__(
        self,
        *,
        on_activity_analysis: AnalysisHandler | None = None,
        on_collected: CollectedHandler | None = None,
        clock: Callable[[], datetime] | None = None,
    ) -> None:
        self.on_activity_analysis = on_activity_analysis
        self.on_collected = on_collected
        self._clock = clock or (lambda: datetime.now(timezone.utc))
        self._counts: Counter[str] = Counter()
        self._lock = threading.RLock()

    @property
    def collected_counts(self) -> dict[str, int]:
        with self._lock:
            return dict(self._counts)

    def collect(self, event: object) -> CollectedObservation:
        """Normalize one supported source event and forward the common envelope."""

        source, event_type, observed_at, payload = self._normalize(event)
        received_at = self._clock()
        if received_at.tzinfo is None or received_at.utcoffset() is None:
            raise ValueError("collector clock must return an aware datetime")
        envelope = CollectedObservation.model_validate(
            {
                "source": source,
                "event_type": event_type,
                "observed_at": observed_at,
                "received_at": received_at,
                "payload": payload,
            }
        )
        with self._lock:
            self._counts[source] += 1
        self._notify(self.on_collected, envelope, "collected-event subscriber")
        self._notify(self.on_activity_analysis, envelope, "Activity Analysis handler")
        return envelope

    def collect_batch(self, events: Iterable[object]) -> tuple[CollectedObservation, ...]:
        """Collect an ordered batch, preserving the source event sequence."""

        return tuple(self.collect(event) for event in events)

    @staticmethod
    def _normalize(event: object) -> tuple[str, str, datetime, dict[str, object]]:
        if isinstance(event, ScreenObservation):
            return (
                "screen",
                "screen_observation",
                event.captured_at,
                event.model_dump(mode="json"),
            )
        if isinstance(event, _APPLICATION_EVENTS):
            observed_at = (
                event.session_end
                if isinstance(event, ApplicationSessionEvent)
                else event.timestamp
            )
            return "application", event.event_type, observed_at, asdict(event)
        if isinstance(event, _BROWSER_EVENTS):
            observed_at = (
                event.session_end
                if isinstance(event, WebsiteUsageSessionEvent)
                else event.timestamp
            )
            return "browser", event.event_type, observed_at, asdict(event)
        if is_dataclass(event):
            raise UnsupportedObservationError(
                f"Unsupported observation dataclass: {type(event).__name__}"
            )
        raise UnsupportedObservationError(
            "Expected a validated ScreenObservation or an application/browser event dataclass."
        )

    @staticmethod
    def _notify(
        handler: Callable[[CollectedObservation], None] | None,
        observation: CollectedObservation,
        label: str,
    ) -> None:
        if handler is None:
            return
        try:
            handler(observation)
        except Exception:
            # Keep observation producers isolated from a downstream analyzer fault.
            logger.exception("%s failed for observation type %s", label, observation.event_type)


__all__ = ["ObservationCollector", "UnsupportedObservationError"]
