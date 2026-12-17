"""Typed request, conversation, and streamed event contracts for AI Brain."""
from __future__ import annotations

import uuid
from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field


class ChatRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")
    query: str = Field(min_length=1, max_length=8000)
    conversation_id: uuid.UUID | None = None
    response_mode: Literal["text", "voice", "both"] = "text"


class ChatResponse(BaseModel):
    conversation_id: uuid.UUID
    text: str
    intent: str
    memory_used: bool
    provenance: list[str] = Field(default_factory=list)
    insufficient_context: bool = False
    date_start: str | None = None
    date_end: str | None = None
    timezone_name: str = "UTC"
    metrics: dict[str, Any] = Field(default_factory=dict)
    warnings: list[str] = Field(default_factory=list)


class VoiceQuery(BaseModel):
    model_config = ConfigDict(extra="forbid")
    audio_base64: str = Field(min_length=8, max_length=16_000_000)
    media_type: Literal["audio/wav", "audio/x-wav"] = "audio/wav"
    conversation_id: uuid.UUID | None = None
    response_mode: Literal["text", "voice", "both"] = "both"


class VoiceResponse(ChatResponse):
    transcript: str
    audio_base64: str | None = None
    audio_media_type: str | None = None


class BrainHealth(BaseModel):
    ready: bool
    provider: str
    model: str
    detail: str | None = None


class BrainEvent(BaseModel):
    type: str
    conversation_id: uuid.UUID | None = None
    data: dict[str, Any] = Field(default_factory=dict)
