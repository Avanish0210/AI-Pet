"""Dataclasses used by application observation."""

from app.monitoring.application_observation.models.application_event import (
    ApplicationEvent,
    ApplicationSessionEvent,
    ApplicationSwitchEvent,
    WindowChangeEvent,
)
from app.monitoring.application_observation.models.application_info import ApplicationInfo

__all__ = [
    "ApplicationEvent",
    "ApplicationInfo",
    "ApplicationSessionEvent",
    "ApplicationSwitchEvent",
    "WindowChangeEvent",
]
