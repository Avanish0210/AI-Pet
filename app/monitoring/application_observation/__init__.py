"""Foreground application metadata observation services."""

from app.monitoring.application_observation.config import ApplicationObservationConfig
from app.monitoring.application_observation.models.application_event import (
    ApplicationSessionEvent,
    ApplicationSwitchEvent,
    WindowChangeEvent,
)
from app.monitoring.application_observation.models.application_info import ApplicationInfo
from app.monitoring.application_observation.observer import ApplicationObserver

__all__ = [
    "ApplicationInfo",
    "ApplicationObservationConfig",
    "ApplicationObserver",
    "ApplicationSessionEvent",
    "ApplicationSwitchEvent",
    "WindowChangeEvent",
]
