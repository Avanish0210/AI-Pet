"""User-facing reasoning pipeline over the existing Memory Engine."""
from __future__ import annotations

import json
import logging
import uuid
from collections.abc import AsyncIterator

from app.brain.context import ConversationStore, MemoryRetrievalOrchestrator
from app.brain.intent import IntentUnderstandingEngine
from app.brain.providers.base import LLMProvider, Message
from app.monitoring.memory_engine.models import MemorySearchResult

logger = logging.getLogger(__name__)

_SYSTEM = """You are FocusPaw, a concise and thoughtful personal AI companion.
Answer naturally and keep the response useful and proportionate.
Never invent the user's activity, history, goals, or personal details.
When a memory package is supplied, treat it as the only source of personal-history facts.
Preserve uncertainty and distinguish estimates from exact stored totals.
For numeric questions, use the provided database metrics exactly; do not recalculate them.
If memory is missing, insufficient, or unavailable, say so plainly and ask a useful follow-up.
Do not claim that a goal, task, or productivity trend exists unless memory supports it.
Conversation turns are short-term context and are not long-term personal memories."""


class BrainService:
    def __init__(self, provider: LLMProvider, *, retrieval_service=None,
                 conversations: ConversationStore | None = None, max_tokens: int = 900):
        self.provider = provider
        self.conversations = conversations or ConversationStore()
        self.intent = IntentUnderstandingEngine(provider)
        self.retrieval = MemoryRetrievalOrchestrator(retrieval_service)
        self.max_tokens = max_tokens

    async def stream(self, query: str, conversation_id: uuid.UUID | None = None) -> AsyncIterator[dict]:
        conversation = await self.conversations.get(conversation_id)
        async with conversation.lock:
            yield {"type": "conversation", "conversation_id": str(conversation.id)}
            intent = await self.intent.understand(query, conversation.turns)
            yield {"type": "status", "status": "retrieving" if intent.requires_memory else "thinking",
                   "intent": intent.intent}
            memory = self.retrieval.retrieve(query, intent, conversation)
            conversation.add("user", query)
            provider_messages = self._messages(conversation.turns, intent, memory)
            pieces: list[str] = []
            try:
                async for piece in self.provider.stream(provider_messages, max_tokens=self.max_tokens):
                    if piece:
                        pieces.append(piece)
                        yield {"type": "delta", "text": piece}
            except Exception:
                # Never log user text, retrieved memory, provider bodies, or credentials.
                logger.exception("AI Brain generation failed")
                raise
            answer = "".join(pieces).strip()
            if answer:
                conversation.add("assistant", answer)
            yield {
                "type": "done",
                "conversation_id": str(conversation.id),
                "intent": intent.intent,
                "memory_used": memory is not None and bool(
                    memory.episodic or memory.semantic or memory.summaries
                    or memory.context.strip() or memory.metrics or memory.provenance
                ),
                "insufficient_context": bool(memory and memory.insufficient_context),
                "provenance": memory.provenance if memory else [],
                "metrics": memory.metrics if memory else {},
                "date_start": memory.date_start.isoformat() if memory and memory.date_start else None,
                "date_end": memory.date_end.isoformat() if memory and memory.date_end else None,
                "timezone_name": memory.timezone_name if memory else "UTC",
                "warnings": memory.warnings if memory else [],
            }

    def _messages(self, turns: list[Message], intent, memory: MemorySearchResult | None) -> list[Message]:
        if memory is None:
            memory_text = "No memory retrieval was requested for this turn. Do not claim personal history."
        else:
            package = {
                "intent": intent.intent,
                "insufficient_context": memory.insufficient_context,
                "date_range": {
                    "start": memory.date_start.isoformat() if memory.date_start else None,
                    "end": memory.date_end.isoformat() if memory.date_end else None,
                    "timezone": memory.timezone_name,
                },
                "metrics": memory.metrics,
                "context": memory.context,
                "provenance": memory.provenance,
                "warnings": memory.warnings,
            }
            memory_text = json.dumps(package, ensure_ascii=False, default=str)[:12000]
        system = f"{_SYSTEM}\n\nValidated memory retrieval package:\n{memory_text}"
        return [Message("system", system), *turns]
