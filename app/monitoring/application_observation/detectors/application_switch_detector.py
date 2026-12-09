"""Emit events only when app identity or foreground window changes."""

from __future__ import annotations

from app.monitoring.application_observation.models.application_event import (
    ApplicationSwitchEvent,
    WindowChangeEvent,
)
from app.monitoring.application_observation.models.application_info import ApplicationInfo


class ApplicationSwitchDetector:
    def __init__(self) -> None:
        self._previous: ApplicationInfo | None = None

    @property
    def current_application(self) -> ApplicationInfo | None:
        return self._previous

    def observe(
        self,
        current: ApplicationInfo | None,
    ) -> tuple[ApplicationSwitchEvent | None, WindowChangeEvent | None]:
        previous = self._previous
        if current is None:
            # A missing foreground window ends continuity; the next app starts
            # a fresh baseline and must not be reported as a false app switch.
            self._previous = None
            return None, None

        self._previous = current
        if previous is None:
            return None, None
        if previous.application_id != current.application_id:
            return ApplicationSwitchEvent(previous, current, current.observed_at), None
        if previous.window_id != current.window_id:
            return (
                None,
                WindowChangeEvent(
                    application=current,
                    previous_window_handle=previous.window_handle,
                    current_window_handle=current.window_handle,
                    previous_window_title=previous.window_title,
                    current_window_title=current.window_title,
                    timestamp=current.observed_at,
                ),
            )
        return None, None

    def reset(self) -> None:
        self._previous = None


__all__ = ["ApplicationSwitchDetector"]
