"""Ingestion, summaries, retrieval, and bounded context construction."""
from __future__ import annotations

import hashlib
import json
import logging
import os
import re
import uuid
from datetime import date, datetime, time, timedelta, timezone
from typing import Protocol
from urllib.parse import urlparse
from zoneinfo import ZoneInfo

import httpx

from app.monitoring.activity_analyzer.models import ActivityRecord
from app.monitoring.memory_engine.models import EpisodicMemory, MemorySearchResult, MemorySummary, SemanticMemory
from app.monitoring.memory_engine.repository import MemoryRepository

logger = logging.getLogger(__name__)


class SemanticSearchProvider(Protocol):
    """Optional local semantic index adapter; structured SQL stays authoritative."""
    def search(self, query: str, *, limit: int) -> list[SemanticMemory]: ...


class MemoryIngestionService:
    """Idempotently project each persisted activity record into long-term memory."""
    def __init__(self, repository: MemoryRepository): self.repository = repository

    def ingest(self, activity: ActivityRecord) -> EpisodicMemory:
        episode = self.repository.upsert_episode(activity)
        self.repository.update_semantic_facts(episode)
        return episode


class LocalOllamaSummarizer:
    def __init__(self, *, model: str | None = None, base_url: str | None = None, timeout: float = 45):
        self.model = (model or os.getenv("FOCUSPAW_MEMORY_MODEL", "")).strip()
        self.base_url = (base_url or os.getenv("FOCUSPAW_OLLAMA_BASE_URL", "http://127.0.0.1:11434")).rstrip("/")
        self.timeout = timeout
        self._local_endpoint = urlparse(self.base_url).hostname in {"localhost", "127.0.0.1", "::1"}

    def summarize(self, period: str, episodes: list[EpisodicMemory]) -> str | None:
        if not self.model or not self._local_endpoint or not episodes: return None
        facts = [{"category": x.category, "description": x.description[:500], "applications": x.applications,
                  "domains": x.domains, "duration_seconds": round(x.duration_seconds)} for x in episodes]
        prompt = ("Summarize only the supplied activity facts. Do not infer intent, productivity, or missing details. "
                  "Return one concise factual paragraph for " + period + ". Facts: " + json.dumps(facts, ensure_ascii=False))
        try:
            with httpx.Client(timeout=self.timeout, trust_env=False) as client:
                response = client.post(f"{self.base_url}/api/chat", json={"model": self.model,
                    "messages": [{"role": "user", "content": prompt}], "stream": False,
                    "options": {"temperature": 0}})
                response.raise_for_status()
                content = response.json().get("message", {}).get("content")
                return content.strip()[:4000] if isinstance(content, str) and content.strip() else None
        except (httpx.HTTPError, ValueError, TypeError) as exc:
            logger.info("Local memory summarizer unavailable; using factual fallback (%s)", type(exc).__name__)
            return None


class MemorySummarizationService:
    def __init__(self, repository: MemoryRepository, *, timezone_name: str = "UTC", llm=None):
        self.repository, self.zone = repository, ZoneInfo(timezone_name)
        self.llm = llm or LocalOllamaSummarizer()

    def summarize(self, period_type: str, anchor: date) -> MemorySummary:
        if period_type not in {"day", "week", "month"}: raise ValueError("period_type must be day, week, or month")
        if period_type == "day": start_local = anchor; end_local = anchor + timedelta(days=1)
        elif period_type == "week":
            start_local = anchor - timedelta(days=anchor.weekday()); end_local = start_local + timedelta(days=7)
        else:
            start_local = anchor.replace(day=1)
            end_local = (start_local.replace(day=28) + timedelta(days=4)).replace(day=1)
        start = datetime.combine(start_local, time.min, self.zone).astimezone(timezone.utc)
        end = datetime.combine(end_local, time.min, self.zone).astimezone(timezone.utc)
        episodes = self.repository.query_episodes(start=start, end=end, limit=500)
        fingerprint = hashlib.sha256("|".join(f"{e.id}:{e.duration_seconds}:{e.description}" for e in episodes).encode()).hexdigest()
        existing = self.repository.get_summary_fingerprint(period_type, start)
        if existing and existing[0] == fingerprint:
            return existing[1]
        period_label = f"{period_type} of {start_local.isoformat()}"
        content = self.llm.summarize(period_label, episodes) if self.llm else None
        if not content: content = self._fallback(period_type, episodes)
        return self.repository.upsert_summary(period_type, start, end, self.zone.key, content, episodes, fingerprint)

    @staticmethod
    def _fallback(period_type: str, episodes: list[EpisodicMemory]) -> str:
        if not episodes: return f"No recorded activities for this {period_type}."
        category_seconds: dict[str, float] = {}
        apps: list[str] = []
        for item in episodes:
            category_seconds[item.category] = category_seconds.get(item.category, 0) + item.duration_seconds
            for app in item.applications:
                if app not in apps: apps.append(app)
        top = sorted(category_seconds.items(), key=lambda x: x[1], reverse=True)[:3]
        categories = ", ".join(f"{name} ({round(seconds / 60)} minutes)" for name, seconds in top)
        app_text = "; applications included " + ", ".join(apps[:5]) if apps else ""
        return f"Recorded activities covered {categories}{app_text}."


class MemoryQueryUnderstanding:
    """Small deterministic intent/date/entity parser; numbers stay SQL-derived."""
    def __init__(self, timezone_name: str = "UTC"): self.zone = ZoneInfo(timezone_name)

    def parse(self, query: str, *, now: datetime | None = None) -> dict[str, object]:
        local_now = (now or datetime.now(timezone.utc)).astimezone(self.zone)
        q = query.casefold()
        start = end = None
        if "yesterday" in q:
            d = local_now.date() - timedelta(days=1); start = datetime.combine(d, time.min, self.zone); end = start + timedelta(days=1)
        elif "today" in q:
            d = local_now.date(); start = datetime.combine(d, time.min, self.zone); end = start + timedelta(days=1)
        elif "last week" in q:
            d = local_now.date() - timedelta(days=local_now.weekday() + 7); start = datetime.combine(d, time.min, self.zone); end = start + timedelta(days=7)
        elif "last month" in q:
            d = local_now.date().replace(day=1) - timedelta(days=1); d = d.replace(day=1)
            start = datetime.combine(d, time.min, self.zone); end = datetime.combine(local_now.date().replace(day=1), time.min, self.zone)
        elif "this week" in q:
            d = local_now.date() - timedelta(days=local_now.weekday()); start = datetime.combine(d, time.min, self.zone); end = start + timedelta(days=7)
        category = next((c for c in ("Development", "Research", "Communication", "Writing", "Design", "Media", "Browsing") if c.casefold() in q), None)
        if category is None:
            if any(term in q for term in ("coding", "programming", "developing", "software")): category = "Development"
            elif any(term in q for term in ("researching", "research")): category = "Research"
        apps = ("Visual Studio Code", "VS Code", "Chrome", "Firefox", "Edge", "PyCharm", "Slack", "Teams")
        app = next((a for a in apps if a.casefold() in q), None)
        stop_words = {"what", "was", "were", "did", "do", "i", "my", "me", "the", "a", "an", "in", "on", "at", "for", "to", "of", "and", "how", "much", "time", "spend", "spent", "have", "been", "recently", "yesterday", "today", "week", "month", "last", "this"}
        entity_words = {word.casefold() for word in re.findall(r"[a-z0-9]+", app or "")}
        entity_words.update(word.casefold() for word in re.findall(r"[a-z0-9]+", category or ""))
        search_terms = [word for word in re.findall(r"[a-z0-9]+", query.casefold())
                        if word not in stop_words and word not in entity_words]
        if category:
            search_terms = [word for word in search_terms if word not in {"coding", "programming", "developing", "software", "researching", "research"}]
        if any(term in q for term in ("compare", "changed", "change", "compared")):
            intent = "historical_comparison"
        elif any(term in q for term in ("how much", "time spent", "spent time", "most use")):
            intent = "activity_aggregation"
        elif "application" in q or "apps" in q:
            intent = "application_usage"
        elif "project" in q:
            intent = "project_lookup"
        elif start or end:
            intent = "historical_activity"
        else:
            intent = "memory_search"
        return {"start": start.astimezone(timezone.utc) if start else None, "end": end.astimezone(timezone.utc) if end else None,
                "category": category, "application": app, "query": " ".join(search_terms) or None,
                "intent": intent}


class MemoryRetrievalService:
    def __init__(self, repository: MemoryRepository, *, timezone_name: str = "UTC",
        semantic_search: SemanticSearchProvider | None = None):
        self.repository = repository; self.understanding = MemoryQueryUnderstanding(timezone_name)
        self.semantic_search = semantic_search

    def retrieve(self, query: str, *, limit: int = 20) -> MemorySearchResult:
        filters = self.understanding.parse(query)
        filters.pop("intent", None)
        episodes = self.repository.query_episodes(**filters, limit=min(500, limit))
        sem = self.semantic_search.search(query, limit=min(20, limit)) if self.semantic_search else self.repository.list_semantic(query=query, limit=min(20, limit))
        summaries = []
        if filters["start"] and filters["end"]:
            summaries = self.repository.list_summaries(start=filters["start"], end=filters["end"])
        insufficient = not episodes and not sem and not summaries
        context = self._context(episodes, sem, summaries, max_chars=6000)
        return MemorySearchResult(episodic=episodes, semantic=sem, summaries=summaries,
                                  insufficient_context=insufficient, context=context)

    def aggregate_duration(self, **filters) -> dict[str, float | int]:
        """Return factual totals from SQL, never from language-model output."""
        return self.repository.aggregate_duration(**filters)

    def compare_periods(self, *, first_start: datetime, first_end: datetime,
        second_start: datetime, second_end: datetime, **filters) -> dict[str, object]:
        first = self.aggregate_duration(start=first_start, end=first_end, **filters)
        second = self.aggregate_duration(start=second_start, end=second_end, **filters)
        return {"first_period": first, "second_period": second,
            "duration_change_seconds": second["duration_seconds"] - first["duration_seconds"],
            "activity_count_change": second["activity_count"] - first["activity_count"]}

    def search(self, *, start: datetime | None = None, end: datetime | None = None,
        category: str | None = None, application: str | None = None, project: str | None = None,
        domain: str | None = None, keyword: str | None = None, limit: int = 50) -> MemorySearchResult:
        episodes = self.repository.query_episodes(start=start, end=end, category=category,
            application=application, project=project, domain=domain, query=keyword, limit=limit)
        semantic = self.repository.list_semantic(query=keyword, limit=min(20, limit)) if keyword else []
        summaries = self.repository.list_summaries(start=start, end=end) if start and end else []
        insufficient = not episodes and not semantic and not summaries
        return MemorySearchResult(episodic=episodes, semantic=semantic, summaries=summaries,
            insufficient_context=insufficient,
            context=self._context(episodes, semantic, summaries, max_chars=6000))

    @staticmethod
    def _context(episodes, semantic, summaries, *, max_chars):
        lines = []
        for summary in summaries:
            lines.append(f"Summary [{summary.period_type}]: {summary.content}")
        for item in semantic:
            lines.append(f"Known from {item.occurrence_count} recorded occurrence(s): {item.content}")
        for item in episodes:
            lines.append(f"[{item.started_at.isoformat()}] {item.category}: {item.description} ({round(item.duration_seconds / 60)} min)")
        return "\n".join(lines)[:max_chars]


class MemoryContextBuilder:
    def __init__(self, retrieval: MemoryRetrievalService, *, max_context_chars: int = 6000):
        self.retrieval, self.max_context_chars = retrieval, max_context_chars

    def build(self, query: str) -> MemorySearchResult:
        result = self.retrieval.retrieve(query)
        result.context = result.context[:self.max_context_chars]
        return result


class MemoryRetentionService:
    def __init__(self, repository: MemoryRepository, retention_days: int = 0):
        if retention_days < 0: raise ValueError("retention_days cannot be negative")
        self.repository, self.retention_days = repository, retention_days

    def delete_memory(self, memory_id: uuid.UUID) -> bool: return self.repository.delete_episode(memory_id)

    def prune(self, *, now: datetime | None = None) -> int:
        if self.retention_days == 0:
            return 0  # zero means retain indefinitely
        cutoff = (now or datetime.now(timezone.utc)) - timedelta(days=self.retention_days)
        return self.repository.delete_episodes_before(cutoff)

