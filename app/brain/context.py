"""Conversation isolation and an adapter over the existing Memory Engine."""
from __future__ import annotations

import asyncio
import logging
import time
import uuid
from dataclasses import dataclass, field
from datetime import datetime

from app.brain.intent import IntentResult
from app.brain.providers.base import Message
from app.monitoring.memory_engine.models import MemorySearchResult

logger = logging.getLogger(__name__)


@dataclass
class Conversation:
    id: uuid.UUID
    turns: list[Message] = field(default_factory=list)
    last_start: datetime | None = None
    last_end: datetime | None = None
    updated_at: float = field(default_factory=time.monotonic)
    lock: asyncio.Lock = field(default_factory=asyncio.Lock)

    def add(self, role: str, content: str, *, max_turns: int = 20) -> None:
        self.turns.append(Message(role, content))
        self.turns = self.turns[-max_turns * 2:]
        self.updated_at = time.monotonic()


class ConversationStore:
    """Ephemeral per-conversation context; messages never enter long-term memory."""

    def __init__(self, *, idle_ttl_seconds: int = 3600, max_conversations: int = 500):
        self.idle_ttl_seconds = idle_ttl_seconds
        self.max_conversations = max_conversations
        self._items: dict[uuid.UUID, Conversation] = {}
        self._lock = asyncio.Lock()

    async def get(self, conversation_id: uuid.UUID | None = None) -> Conversation:
        now = time.monotonic()
        async with self._lock:
            stale = [key for key, item in self._items.items()
                     if now - item.updated_at > self.idle_ttl_seconds and not item.lock.locked()]
            for key in stale:
                self._items.pop(key, None)
            key = conversation_id or uuid.uuid4()
            item = self._items.get(key)
            if item is None:
                if len(self._items) >= self.max_conversations:
                    oldest = min((value for value in self._items.values() if not value.lock.locked()),
                                 key=lambda value: value.updated_at, default=None)
                    if oldest is None:
                        raise RuntimeError("Conversation capacity is temporarily full")
                    self._items.pop(oldest.id, None)
                item = Conversation(key)
                self._items[key] = item
            item.updated_at = now
            return item


class MemoryRetrievalOrchestrator:
    """Call Memory Engine APIs and carry a prior date into follow-up questions."""

    def __init__(self, retrieval_service=None):
        self.retrieval_service = retrieval_service

    def retrieve(self, query: str, intent: IntentResult, conversation: Conversation) -> MemorySearchResult | None:
        service = self.retrieval_service
        if not intent.requires_memory:
            return None
        if service is None:
            return MemorySearchResult(insufficient_context=True, intent=intent.intent,
                warnings=["Memory Engine is unavailable; personal-history questions cannot be verified."])
        try:
            parsed = service.understanding.parse(intent.normalized_query)
            start, end = parsed["start"], parsed["end"]
            if start is not None and end is not None:
                conversation.last_start, conversation.last_end = start, end
            elif intent.is_follow_up and conversation.last_start and conversation.last_end:
                result = service.search(
                    start=conversation.last_start,
                    end=conversation.last_end,
                    category=parsed["category"],
                    application=parsed["application"],
                    domain=parsed["domain"],
                    project=parsed["project"],
                    keyword=parsed["query"],
                    limit=50,
                )
                result.intent = intent.intent
                result.timezone_name = service.understanding.timezone_name
                result.date_start, result.date_end = conversation.last_start, conversation.last_end
                if intent.intent == "activity_aggregation":
                    result.metrics = service.aggregate_duration(
                        start=conversation.last_start, end=conversation.last_end,
                        category=parsed["category"], application=parsed["application"],
                    )
                return result
            return service.retrieve(intent.normalized_query)
        except Exception as exc:
            logger.error("Memory retrieval failed (%s)", type(exc).__name__)
            return MemorySearchResult(insufficient_context=True, intent=intent.intent,
                warnings=["Memory retrieval failed; personal-history facts are unavailable for this response."])
