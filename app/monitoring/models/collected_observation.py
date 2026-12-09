"""Common envelope passed from observation sources to Activity Analysis."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator


class CollectedObservation(BaseModel):
    """Source-tagged, JSON-serializable observation; contains no image bytes."""

    model_config = ConfigDict(extra="forbid")

    observation_id: uuid.UUID = Field(default_factory=uuid.uuid4)
    source: Literal["screen", "application", "browser"]
    event_type: str = Field(min_length=1, max_length=80)
    observed_at: AwareDatetime
    received_at: AwareDatetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    payload: dict[str, Any]

    @field_validator("observed_at", "received_at")
    @classmethod
    def normalize_timestamps(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)
