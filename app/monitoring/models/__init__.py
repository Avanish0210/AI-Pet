"""Validated monitoring data models."""

from app.monitoring.models.screen_observation import ScreenObservation
from app.monitoring.models.collected_observation import CollectedObservation

__all__ = ["CollectedObservation", "ScreenObservation"]
