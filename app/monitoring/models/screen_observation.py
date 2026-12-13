"""Validated structured observation schemas."""

from __future__ import annotations

import uuid
from datetime import datetime, timezone
from typing import Any, Literal

from pydantic import AwareDatetime, BaseModel, ConfigDict, Field, field_validator

ScreenType = Literal[
    "application_ui",
    "code_editor",
    "browser",
    "document",
    "chart",
    "diagram",
    "video",
    "image",
    "desktop",
    "unknown",
]


class ObservationWord(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=5000)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    screen_x: int
    screen_y: int
    screen_width: int = Field(gt=0)
    screen_height: int = Field(gt=0)
    confidence: float = Field(ge=0, le=100)


class ObservationTextRegion(BaseModel):
    model_config = ConfigDict(extra="forbid")

    text: str = Field(min_length=1, max_length=5000)
    x: int = Field(ge=0)
    y: int = Field(ge=0)
    width: int = Field(gt=0)
    height: int = Field(gt=0)
    screen_x: int
    screen_y: int
    screen_width: int = Field(gt=0)
    screen_height: int = Field(gt=0)
    confidence: float = Field(ge=0, le=100)
    words: list[ObservationWord] = Field(max_length=500)


class ObservationVisualElement(BaseModel):
    model_config = ConfigDict(extra="forbid")

    kind: Literal[
        "chart",
        "diagram",
        "video",
        "image",
        "application_control",
        "code_region",
        "document_region",
        "other",
    ]
    description: str = Field(min_length=1, max_length=500)
    confidence: float = Field(ge=0, le=1)
    visible_text: str | None = Field(default=None, max_length=300)


class ScreenObservation(BaseModel):
    """Pydantic-validated record sent to PostgreSQL and Activity Analyzer."""

    model_config = ConfigDict(extra="forbid")

    id: uuid.UUID = Field(default_factory=uuid.uuid4)
    monitor_id: int = Field(ge=1)
    is_primary: bool
    captured_at: AwareDatetime
    processed_at: AwareDatetime = Field(default_factory=lambda: datetime.now(timezone.utc))
    dedupe_bucket: AwareDatetime
    dedupe_fingerprint: str = Field(pattern=r"^[a-f0-9]{64}$")
    source_image_hash: str = Field(pattern=r"^[a-f0-9]{64}$")
    screen_width: int = Field(gt=0)
    screen_height: int = Field(gt=0)
    screen_type: ScreenType | None = None
    ocr_language: str | None = Field(default=None, max_length=32)
    ocr_engine: str | None = Field(default=None, max_length=80)
    ocr_text: str = Field(default="", max_length=50_000)
    ocr_confidence: float | None = Field(default=None, ge=0, le=100)
    ocr_regions: list[ObservationTextRegion] = Field(default_factory=list, max_length=2000)
    vision_summary: str | None = Field(default=None, max_length=1200)
    vision_context: str | None = Field(default=None, max_length=1200)
    vision_confidence: float | None = Field(default=None, ge=0, le=1)
    vision_model: str | None = Field(default=None, max_length=120)
    vision_elements: list[ObservationVisualElement] = Field(
        default_factory=list,
        max_length=30,
    )
    capture_metadata: dict[str, Any] = Field(default_factory=dict)

    @field_validator("captured_at", "processed_at", "dedupe_bucket")
    @classmethod
    def normalize_timestamps(cls, value: datetime) -> datetime:
        return value.astimezone(timezone.utc)

