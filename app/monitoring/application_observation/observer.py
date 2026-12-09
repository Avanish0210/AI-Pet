"""Poll the active application and emit switch and usage-session events."""

from __future__ import annotations

import logging
import threading
from datetime import datetime, timezone
from typing import Callable

from app.monitoring.application_observation.collectors.active_window_collector import (
    ActiveApplicationCollector,
    ActiveWindowCollector,
)
from app.monitoring.application_observation.config import ApplicationObservationConfig
from app.monitoring.application_observation.detectors.application_switch_detector import (
    ApplicationSwitchDetector,
)
from app.monitoring.application_observation.models.application_event import (
    ApplicationEvent,
    ApplicationSessionEvent,
    ApplicationSwitchEvent,
    WindowChangeEvent,
)
from app.monitoring.application_observation.models.application_info import ApplicationInfo
from app.monitoring.application_observation.trackers.application_duration_tracker import (
    ApplicationDurationTracker,
)

logger = logging.getLogger(__name__)
EventHandler = Callable[[ApplicationEvent], None]


class ApplicationObserver:
    """Observe foreground application metadata without screen contents/input."""

    def __init__(
        self,
        collector: ActiveApplicationCollector | None = None,
        *,
        config: ApplicationObservationConfig | None = None,
        on_event: EventHandler | None = None,
        on_switch: Callable[[ApplicationSwitchEvent], None] | None = None,
        on_session: Callable[[ApplicationSessionEvent], None] | None = None,
        on_window_change: Callable[[WindowChangeEvent], None] | None = None,
        monotonic_clock: Callable[[], float] | None = None,
    ) -> None:
        self.config = config or ApplicationObservationConfig()
        self.collector = collector or ActiveWindowCollector()
        self.on_event = on_event
        self.on_switch = on_switch
        self.on_session = on_session
        self.on_window_change = on_window_change
        self._detector = ApplicationSwitchDetector()
        self._tracker = (
            ApplicationDurationTracker(monotonic_clock=monotonic_clock)
            if monotonic_clock is not None
            else ApplicationDurationTracker()
        )
        self._stop_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._poll_lock = threading.RLock()
        logger.setLevel(self.config.logging_level)

    @property
    def cumulative_usage_seconds(self) -> dict[str, float]:
        return self._tracker.cumulative_usage_seconds

    @property
    def current_application(self) -> ApplicationInfo | None:
        return self._detector.current_application

    @property
    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def poll_once(self) -> tuple[ApplicationEvent, ...]:
        """Collect once; safe for direct calls in addition to background mode."""

        if not self.config.enabled:
            return ()
        with self._poll_lock:
            try:
                application = self.collector.get_active_application()
            except Exception:
                logger.exception("Active application collection failed")
                application = None

            if application is not None and not isinstance(application, ApplicationInfo):
                logger.error("Collector returned an invalid application record")
                application = None

            observed_at = (
                application.observed_at if application is not None else datetime.now(timezone.utc)
            )
            switch_event, window_event = self._detector.observe(application)
            events: list[ApplicationEvent] = []
            session_event = None
            if self.config.usage_tracking_enabled:
                session_event = self._tracker.observe(application, observed_at=observed_at)
                if session_event is not None:
                    events.append(session_event)
            if switch_event is not None:
                events.append(switch_event)
            if window_event is not None:
                events.append(window_event)

            for event in events:
                self._emit(event)
            return tuple(events)

    def start(self) -> None:
        """Start polling in a background thread; disabled config is a no-op."""

        if not self.config.enabled:
            logger.info("Application observation is disabled")
            return
        if self.is_running:
            return
        self._stop_event.clear()
        self._thread = threading.Thread(
            target=self._run,
            name="application-observer",
            daemon=True,
        )
        self._thread.start()

    def stop(self, timeout: float | None = 5.0) -> ApplicationSessionEvent | None:
        """Stop polling and finalize the active session using monotonic time."""

        self._stop_event.set()
        thread = self._thread
        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)
            if thread.is_alive():
                raise TimeoutError("Application observer did not stop before timeout")
        self._thread = None
        with self._poll_lock:
            event = (
                self._tracker.stop()
                if self.config.usage_tracking_enabled
                else None
            )
            self._detector.reset()
            if event is not None:
                self._emit(event)
            return event

    def _run(self) -> None:
        while not self._stop_event.is_set():
            self.poll_once()
            self._stop_event.wait(self.config.poll_interval_seconds)

    def _emit(self, event: ApplicationEvent) -> None:
        if self.on_event is not None:
            self._call_handler(self.on_event, event)
        if isinstance(event, ApplicationSwitchEvent) and self.on_switch is not None:
            self._call_handler(self.on_switch, event)
        elif isinstance(event, ApplicationSessionEvent) and self.on_session is not None:
            self._call_handler(self.on_session, event)
        elif isinstance(event, WindowChangeEvent) and self.on_window_change is not None:
            self._call_handler(self.on_window_change, event)

    @staticmethod
    def _call_handler(handler, event: ApplicationEvent) -> None:
        try:
            handler(event)
        except Exception:
            logger.exception("Application observation event handler failed")


__all__ = ["ApplicationObserver", "EventHandler"]
