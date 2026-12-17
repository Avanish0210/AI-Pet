"""Validated activity records written by Activity Analyzer."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

ActivityCategory = Literal[
    "Development",
    "Research",
    "Communication",
    "Writing",
    "Design",
    "Media",
    "Browsing",
    "System",
    "Other",
]


class ActivityRecord(BaseModel):
    """A correlated, classified working session with source evidence metadata."""

    model_config = ConfigDict(extra="forbid", validate_assignment=True)

    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    category: ActivityCategory
    title: str = Field(min_length=1, max_length=200)
    description: str = Field(min_length=1, max_length=2000)
    started_at: AwareDatetime
    last_observed_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    duration_seconds: float = Field(default=0, ge=0)
    confidence: float = Field(ge=0, le=1)
    observation_count: int = Field(default=1, ge=1)
    applications: list[str] = Field(default_factory=list, max_length=50)
    domains: list[str] = Field(default_factory=list, max_length=100)
    sources: list[Literal["screen", "application", "browser"]] = Field(
        default_factory=list,
        max_length=3,
    )
    source_counts: dict[str, int] = Field(default_factory=dict)
    evidence: list[str] = Field(default_factory=list, max_length=100)
    metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("started_at", "last_observed_at", "ended_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime | None) -> datetime | None:
        return value.astimezone(timezone.utc) if value is not None else None

    @property
    def is_active(self) -> bool:
        return self.ended_at is None
