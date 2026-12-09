"""Standardized application switch, window, and usage-session events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TypeAlias

from app.monitoring.application_observation.models.application_info import ApplicationInfo


@dataclass(frozen=True, slots=True)
class ApplicationSwitchEvent:
    previous_application: ApplicationInfo
    current_application: ApplicationInfo
    timestamp: datetime
    event_type: str = "application_switch"


@dataclass(frozen=True, slots=True)
class WindowChangeEvent:
    application: ApplicationInfo
    previous_window_handle: int | None
    current_window_handle: int | None
    previous_window_title: str
    current_window_title: str
    timestamp: datetime
    event_type: str = "application_window_change"


@dataclass(frozen=True, slots=True)
class ApplicationSessionEvent:
    application: ApplicationInfo
    session_start: datetime
    session_end: datetime
    duration_seconds: float
    event_type: str = "application_session"


ApplicationEvent: TypeAlias = ApplicationSwitchEvent | WindowChangeEvent | ApplicationSessionEvent
