"""LLM-assisted intent understanding with a conservative local fallback."""
from __future__ import annotations

import re
from typing import Literal

from pydantic import BaseModel, Field, ValidationError

from app.brain.providers.base import LLMProvider, Message


class IntentResult(BaseModel):
    intent: Literal[
        "general_conversation", "historical_activity", "activity_aggregation",
        "application_usage", "daily_summary", "weekly_summary",
        "productivity_analysis", "goal_related", "follow_up",
    ] = "historical_activity"
    requires_memory: bool = True
    normalized_query: str = Field(min_length=1, max_length=1000)
    is_follow_up: bool = False


_GREETINGS = re.compile(
    r"^\s*(hi|hello|hey|good morning|good afternoon|good evening|thanks|thank you)"
    r"(?:[\s,!.?]+(?:how are you|hope you are well))?[\s!.?]*$",
    re.I,
)
_PERSONAL = re.compile(
    r"\b(i|my|me|we|today|yesterday|last week|this week|last month|this month|"
    r"worked|work|study|studied|activity|activities|application|applications|"
    r"productivity|project|goal|progress|spent time|how long)\b",
    re.I,
)
_FOLLOW_UP = re.compile(r"\b(which one|what about|and then|that|those|it|more|most|instead|same period)\b", re.I)


class IntentUnderstandingEngine:
    """Use the configured LLM for flexible intent parsing, then constrain it."""

    def __init__(self, provider: LLMProvider):
        self.provider = provider

    async def understand(self, query: str, history: list[Message]) -> IntentResult:
        fallback = self._fallback(query, bool(history))
        if _GREETINGS.match(query):
            return IntentResult(intent="general_conversation", requires_memory=False,
                                normalized_query=query.strip(), is_follow_up=False)
        recent = "\n".join(f"{m.role}: {m.content[-600:]}" for m in history[-4:])
        prompt = (
            "Classify the user's message for a personal activity-memory assistant. "
            "Return one JSON object only with intent (general_conversation, historical_activity, "
            "activity_aggregation, application_usage, daily_summary, weekly_summary, "
            "productivity_analysis, goal_related, follow_up), requires_memory (boolean), "
            "normalized_query (short standalone memory search request), and is_follow_up (boolean). "
            "Use prior turns only to resolve references such as which one. Do not answer the user. "
            "Personal history, time totals, application use, projects, goals, and productivity require memory. "
            f"Prior conversation:\n{recent or '(none)'}\nUser message: {query}"
        )
        try:
            raw = await self.provider.complete(
                [Message("system", "You are a strict structured intent parser."),
                 Message("user", prompt)],
                max_tokens=220,
            )
            start, end = raw.find("{"), raw.rfind("}")
            parsed = IntentResult.model_validate_json(raw[start:end + 1]) if start >= 0 and end > start else None
            if parsed is None:
                return fallback
            if _PERSONAL.search(query):
                parsed.requires_memory = True
            if history and _FOLLOW_UP.search(query):
                parsed.is_follow_up = True
                parsed.requires_memory = True
            return parsed
        except (Exception, ValidationError):
            return fallback

    @staticmethod
    def _fallback(query: str, has_history: bool) -> IntentResult:
        text = query.casefold()
        follow_up = has_history and bool(_FOLLOW_UP.search(query))
        if follow_up:
            intent = "follow_up"
        elif any(token in text for token in ("how much", "how long", "duration", "time did i spend", "total time")):
            intent = "activity_aggregation"
        elif any(token in text for token in ("application", "applications", "which apps", "app usage")):
            intent = "application_usage"
        elif "goal" in text or "progress toward" in text:
            intent = "goal_related"
        elif any(token in text for token in ("productivity", "productive")):
            intent = "productivity_analysis"
        elif "weekly summary" in text or "this week" in text or "last week" in text:
            intent = "weekly_summary"
        elif "daily summary" in text or "summary today" in text:
            intent = "daily_summary"
        else:
            intent = "historical_activity"
        requires_memory = bool(_PERSONAL.search(query) or follow_up)
        if not requires_memory and len(text.split()) < 8:
            intent = "general_conversation"
        return IntentResult(intent=intent, requires_memory=requires_memory,
                            normalized_query=query.strip(), is_follow_up=follow_up)
