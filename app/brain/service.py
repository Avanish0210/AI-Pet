"""User-facing reasoning pipeline over the existing Memory Engine."""
from __future__ import annotations

import json
import logging
import re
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
FocusPaw is connected to a local activity memory. When the validated memory package below contains records, you have access to those retrieved records and must answer from them. Never claim that you lack access to personal data, browsing history, or activity tracking when retrieved records are present.
Treat the memory package as the only source of personal-history facts.
Preserve uncertainty and distinguish estimates from exact stored totals.
For numeric questions, use the provided database metrics exactly; do not recalculate them.
If the package says insufficient_context is true, or contains no records, say that no matching activity records were found. Do not claim the system has no access.
Do not claim that a goal, task, or productivity trend exists unless memory supports it.
Conversation turns are short-term context and are not long-term personal memories."""

_NO_MEMORY_ACCESS = re.compile(
    r"\b(?:don't|do not|cannot|can't) have access to|"
    r"(?:can't|cannot) access (?:your )?(?:personal|activity|browsing)|"
    r"unable to (?:access|track) (?:your )?(?:personal|activity|browsing)",
    re.IGNORECASE,
)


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
                        # Memory answers are buffered so a contradictory privacy
                        # refusal can be replaced before it is shown or spoken.
                        if not intent.requires_memory:
                            yield {"type": "delta", "text": piece}
            except Exception:
                # Never log user text, retrieved memory, provider bodies, or credentials.
                logger.exception("AI Brain generation failed")
                raise
            answer = "".join(pieces).strip()
            if intent.requires_memory:
                if memory and _has_retrieved_evidence(memory) and _NO_MEMORY_ACCESS.search(answer):
                    logger.warning("Brain denied memory access despite retrieved activity records; using factual memory fallback")
                    answer = _factual_memory_fallback(memory)
                if answer:
                    yield {"type": "delta", "text": answer}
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


def _has_retrieved_evidence(memory: MemorySearchResult) -> bool:
    return bool(memory.context.strip() or memory.metrics or memory.episodic or memory.semantic or memory.summaries)


def _factual_memory_fallback(memory: MemorySearchResult) -> str:
    """State retrieved facts plainly if the LLM incorrectly claims no access."""
    summary = next((item for item in memory.summaries if item.period_type == "day"), None)
    if summary is None and memory.summaries:
        summary = memory.summaries[0]
    if summary and summary.content.strip():
        return f"Your recorded activity summary says: {summary.content.strip()}"

    if memory.metrics:
        metrics = memory.metrics
        duration = metrics.get("duration_seconds")
        count = metrics.get("activity_count")
        if duration is not None or count is not None:
            minutes = round(float(duration or 0) / 60)
            return f"Your activity records show {count or 0} activities totaling about {minutes} minutes."

    if memory.episodic:
        totals: dict[str, float] = {}
        for episode in memory.episodic:
            totals[episode.category] = totals.get(episode.category, 0.0) + episode.duration_seconds
        categories = sorted(totals.items(), key=lambda pair: (-pair[1], pair[0].casefold()))[:3]
        category_text = ", ".join(f"{name} ({round(seconds / 60)} minutes)" for name, seconds in categories)
        descriptions = list(dict.fromkeys(item.description.strip() for item in memory.episodic if item.description.strip()))[:3]
        details = " Recent recorded activities include " + "; ".join(descriptions) + "." if descriptions else ""
        return f"Your activity records show {category_text}.{details}"

    if memory.semantic:
        facts = "; ".join(item.content.strip() for item in memory.semantic[:3] if item.content.strip())
        if facts:
            return f"Your stored activity notes say: {facts}"
    return "I found activity records, but could not turn them into a reliable summary. Try asking about a specific date or application."
