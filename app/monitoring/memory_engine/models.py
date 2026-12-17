"""Validated public schemas used by memory services and retrieval clients."""
from __future__ import annotations

import uuid
from datetime import datetime
from typing import Literal
from pydantic import AwareDatetime, BaseModel, ConfigDict, Field


class EpisodicMemory(BaseModel):
    model_config = ConfigDict(extra="forbid")
    id: uuid.UUID
    activity_id: uuid.UUID
    description: str
    category: str
    applications: list[str] = Field(default_factory=list)
    domains: list[str] = Field(default_factory=list)
    project: str | None = None
    started_at: AwareDatetime
    ended_at: AwareDatetime | None = None
    duration_seconds: float = Field(ge=0)
    evidence: list[str] = Field(default_factory=list)
    sources: list[str] = Field(default_factory=list)
    confidence: float = Field(ge=0, le=1)
    created_at: AwareDatetime


class SemanticMemory(BaseModel):
    id: uuid.UUID
    content: str
    category: str
    supporting_memory_ids: list[uuid.UUID]
    confidence: float
    first_observed_at: AwareDatetime
    last_observed_at: AwareDatetime
    occurrence_count: int
    created_at: AwareDatetime
    updated_at: AwareDatetime


class MemorySummary(BaseModel):
    id: uuid.UUID
    period_type: Literal["day", "week", "month"]
    period_start: AwareDatetime
    period_end: AwareDatetime
    timezone_name: str
    content: str
    supporting_memory_ids: list[uuid.UUID]
    generated_at: AwareDatetime


class MemorySearchResult(BaseModel):
    episodic: list[EpisodicMemory] = Field(default_factory=list)
    semantic: list[SemanticMemory] = Field(default_factory=list)
    summaries: list[MemorySummary] = Field(default_factory=list)
    insufficient_context: bool = False
    context: str = ""
    intent: str = "memory_search"
    timezone_name: str = "UTC"
    date_start: AwareDatetime | None = None
    date_end: AwareDatetime | None = None
    metrics: dict[str, object] = Field(default_factory=dict)
    provenance: list[str] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)

