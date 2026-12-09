"""Configuration for foreground application observation."""

from __future__ import annotations

import logging
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class ApplicationObservationConfig:
    enabled: bool = True
    usage_tracking_enabled: bool = True
    poll_interval_seconds: float = 1.0
    logging_level: int = logging.INFO

    def __post_init__(self) -> None:
        if self.poll_interval_seconds <= 0:
            raise ValueError("poll_interval_seconds must be greater than zero")
        if not isinstance(self.logging_level, int):
            raise TypeError("logging_level must be a logging level integer")
