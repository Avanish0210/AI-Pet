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
    """Deterministic parser for common memory queries and temporal filters."""

    def __init__(self, timezone_name: str = "UTC"):
        self.zone = ZoneInfo(timezone_name)
        self.timezone_name = timezone_name

    def parse(self, query: str, *, now: datetime | None = None) -> dict[str, object]:
        local_now = (now or datetime.now(timezone.utc)).astimezone(self.zone)
        q = query.casefold()
        today = local_now.date()
        start = end = None
        comparison = None

        def bounds(first_day: date, days: int) -> tuple[datetime, datetime]:
            left = datetime.combine(first_day, time.min, self.zone)
            return left, left + timedelta(days=days)

        this_week, _ = bounds(today - timedelta(days=today.weekday()), 7)
        last_week = this_week - timedelta(days=7)
        this_month = today.replace(day=1)
        last_month = (this_month - timedelta(days=1)).replace(day=1)
        next_month = (this_month.replace(day=28) + timedelta(days=4)).replace(day=1)

        if any(token in q for token in ("compare", " versus ", " vs ", " compared ")):
            if "week" in q and any(token in q for token in ("last", "previous")):
                comparison = (*bounds(last_week.date(), 7), *bounds(this_week.date(), 7))
            elif "month" in q and any(token in q for token in ("last", "previous")):
                comparison = (*bounds(last_month, (this_month - last_month).days),
                              *bounds(this_month, (next_month - this_month).days))

        if comparison:
            start, end = comparison[2], comparison[3]
        elif match := re.search(r"\b(?:past|last)\s+(\d+)\s+(hours?|days?|weeks?)\b", q):
            amount, unit = int(match.group(1)), match.group(2)
            delta = timedelta(hours=amount) if unit.startswith("hour") else timedelta(days=amount * (7 if unit.startswith("week") else 1))
            start, end = local_now - delta, local_now
        elif "yesterday" in q:
            start, end = bounds(today - timedelta(days=1), 1)
        elif "today" in q:
            start, end = bounds(today, 1)
        elif "last week" in q or "previous week" in q:
            start, end = bounds(last_week.date(), 7)
        elif "this week" in q or "week so far" in q:
            start, end = this_week, local_now
        elif "last month" in q or "previous month" in q:
            start, end = bounds(last_month, (this_month - last_month).days)
        elif "this month" in q or "month so far" in q:
            start, end = bounds(this_month, (today - this_month).days + 1)
        elif date_match := re.search(r"\b(\d{4}-\d{2}-\d{2})(?:\s+(?:to|through|until|and)\s+(\d{4}-\d{2}-\d{2}))?\b", q):
            try:
                first = date.fromisoformat(date_match.group(1))
                last = date.fromisoformat(date_match.group(2)) if date_match.group(2) else first
                if last < first:
                    first, last = last, first
                start, end = bounds(first, (last - first).days + 1)
            except ValueError:
                pass
        elif weekday_match := re.search(r"\b(?:on\s+)?(monday|tuesday|wednesday|thursday|friday|saturday|sunday)\b", q):
            weekday_numbers = {name: i for i, name in enumerate(("monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday"))}
            days_back = (today.weekday() - weekday_numbers[weekday_match.group(1)]) % 7
            if days_back == 0 and f"last {weekday_match.group(1)}" in q:
                days_back = 7
            start, end = bounds(today - timedelta(days=days_back), 1)

        clock_match = re.search(r"\b(?:from\s+)?(\d{1,2})(?::(\d{2}))?\s*(am|pm)\s+(?:to|through|-)\s+(\d{1,2})(?::(\d{2}))?\s*(am|pm)\b", q)
        if clock_match:
            def parse_clock(hour_text, minute_text, meridiem):
                hour, minute = int(hour_text), int(minute_text or 0)
                if hour < 1 or hour > 12 or minute > 59:
                    raise ValueError
                return time(hour % 12 + (12 if meridiem == "pm" else 0), minute)
            try:
                local_day = start.date() if start else today
                start = datetime.combine(local_day, parse_clock(clock_match.group(1), clock_match.group(2), clock_match.group(3)), self.zone)
                end = datetime.combine(local_day, parse_clock(clock_match.group(4), clock_match.group(5), clock_match.group(6)), self.zone)
                if end <= start:
                    end += timedelta(days=1)
            except ValueError:
                pass

        category = next((name for name in ("Development", "Research", "Communication", "Writing", "Design", "Media", "Browsing") if name.casefold() in q), None)
        if category is None:
            if any(term in q for term in ("coding", "programming", "developing", "software", "developer")):
                category = "Development"
            elif any(term in q for term in ("researching", "research")):
                category = "Research"

        aliases = {
            "code": ("visual studio code", "vs code", "vscode", "vscodium", "code.exe", "code"),
            "chrome": ("google chrome", "chrome.exe", "chrome"),
            "edge": ("microsoft edge", "msedge.exe", "edge.exe", "edge"),
            "firefox": ("firefox.exe", "firefox"), "pycharm": ("pycharm64.exe", "pycharm"),
            "slack": ("slack.exe", "slack"), "teams": ("microsoft teams", "teams.exe", "teams"),
        }
        app, app_terms = None, set()
        for canonical, names in aliases.items():
            found = next((name for name in names if re.search(r"(?<![\w])" + re.escape(name) + r"(?![\w])", q)), None)
            if found:
                app = canonical
                app_terms.update(re.findall(r"[a-z0-9]+", found))
                break
        domain_match = re.search(r"\b(?:[a-z0-9-]+\.)+[a-z]{2,}\b", q)
        domain = domain_match.group(0).strip(".") if domain_match else None
        project_match = re.search(r"\bproject\s+(?:named\s+)?([a-z0-9][a-z0-9_.-]{1,})\b", q)
        project = project_match.group(1) if project_match and project_match.group(1) not in {
            "was", "were", "have", "has", "had", "am", "is", "are", "working", "worked",
        } else None

        stop_words = {
            "what", "happened", "happen", "was", "were", "did", "do", "doing", "i", "my", "me", "the", "a", "an",
            "in", "on", "at", "for", "to", "of", "and", "how", "much", "time", "spend", "spent", "use", "used",
            "using", "usage", "application", "applications", "app", "apps", "have", "been", "recently", "today",
            "yesterday", "week", "month", "last", "this", "past", "from", "through", "between", "versus", "vs",
            "compare", "compared", "change", "changed", "minutes", "hours", "days", "most", "usually", "regularly",
            "work", "working", "worked", "activity", "activities", "project", "named", "am", "pm",
            "monday", "tuesday", "wednesday", "thursday", "friday", "saturday", "sunday",
        }
        stop_words.update(app_terms)
        if domain:
            stop_words.update(re.findall(r"[a-z0-9]+", domain))
        if project:
            stop_words.update(re.findall(r"[a-z0-9]+", project))
        stop_words.update(re.findall(r"\d{4}-\d{2}-\d{2}|\d+", q))
        stop_words.update(re.findall(r"[a-z0-9]+", category or ""))
        stop_words.update({"coding", "programming", "developing", "software", "developer", "researching", "research"})
        search_terms = [word for word in re.findall(r"[a-z0-9]+", q) if word not in stop_words]

        if any(token in q for token in ("compare", "changed", "change", "compared", " versus ")):
            intent = "historical_comparison"
        elif any(token in q for token in ("how much", "time spent", "spent time", "how long", "duration", "total time")):
            intent = "activity_aggregation"
        elif "application" in q or "apps" in q or "which apps" in q:
            intent = "application_usage"
        elif "project" in q:
            intent = "project_lookup"
        elif start or end:
            intent = "historical_activity"
        else:
            intent = "memory_search"

        if comparison:
            comparison = tuple(value.astimezone(timezone.utc) for value in comparison)
        return {
            "start": start.astimezone(timezone.utc) if start else None,
            "end": end.astimezone(timezone.utc) if end else None,
            "category": category,
            "application": app,
            "domain": domain,
            "project": project,
            "query": " ".join(search_terms) or None,
            "intent": intent,
            "comparison": comparison,
            "timezone_name": self.timezone_name,
        }

class MemoryRetrievalService:
    def __init__(self, repository: MemoryRepository, *, timezone_name: str = "UTC",
        semantic_search: SemanticSearchProvider | None = None):
        self.repository = repository; self.understanding = MemoryQueryUnderstanding(timezone_name)
        self.semantic_search = semantic_search

    def retrieve(self, query: str, *, limit: int = 20) -> MemorySearchResult:
        parsed = self.understanding.parse(query)
        intent = str(parsed.pop("intent"))
        comparison = parsed.pop("comparison")
        timezone_name = str(parsed.pop("timezone_name"))
        filters = {key: parsed[key] for key in ("start", "end", "category", "application", "domain", "project", "query")}
        requested_limit = min(500, max(1, limit))
        episode_limit = 500 if intent == "application_usage" else requested_limit
        episodes = self.repository.query_episodes(**filters, limit=episode_limit)
        keyword = filters["query"]
        if not episodes and keyword:
            # A phrase that remains after normalization should refine results, but
            # it must not hide otherwise date/category-matching records.
            relaxed = {**filters, "query": None}
            episodes = self.repository.query_episodes(**relaxed, limit=requested_limit)
        semantic_query = keyword or filters["application"] or filters["category"] or filters["domain"] or filters["project"]
        if semantic_query:
            semantic = (self.semantic_search.search(semantic_query, limit=min(20, limit))
                        if self.semantic_search else self.repository.list_semantic(query=semantic_query, limit=min(20, limit)))
        else:
            semantic = []
        summaries = (self.repository.list_summaries(start=filters["start"], end=filters["end"])
                     if filters["start"] and filters["end"] else [])

        metrics: dict[str, object] = {}
        warnings: list[str] = []
        if intent == "activity_aggregation":
            metrics = self.aggregate_duration(start=filters["start"], end=filters["end"],
                category=filters["category"], application=filters["application"],
                domain=filters["domain"], project=filters["project"])
        elif intent == "application_usage":
            totals: dict[str, float] = {}
            counts: dict[str, int] = {}
            for episode in episodes:
                for application in episode.applications:
                    totals[application] = totals.get(application, 0.0) + episode.duration_seconds
                    counts[application] = counts.get(application, 0) + 1
            metrics = {"application_usage": [
                {"application": app, "duration_seconds": duration, "activity_count": counts[app]}
                for app, duration in sorted(totals.items(), key=lambda entry: (-entry[1], entry[0].casefold()))
            ]}
            if not metrics["application_usage"]:
                warnings.append("No application usage records matched this query.")
            elif len(episodes) >= 500:
                warnings.append("Application usage totals use the latest 500 matching activity records; narrow the date range for a complete smaller-period total.")
        elif intent == "historical_comparison":
            if comparison:
                first_start, first_end, second_start, second_end = comparison
                metrics = self.compare_periods(first_start=first_start, first_end=first_end,
                    second_start=second_start, second_end=second_end, category=filters["category"],
                    application=filters["application"], domain=filters["domain"], project=filters["project"])
            else:
                warnings.append("Could not identify both periods for comparison. Try 'compare last week and this week'.")

        insufficient = not episodes and not semantic and not summaries
        if insufficient:
            warnings.append("No stored memory matched the supported filters.")
        provenance = [f"episode:{item.id};activity:{item.activity_id}" for item in episodes]
        provenance += [f"semantic:{item.id};supports:{','.join(map(str, item.supporting_memory_ids))}" for item in semantic]
        provenance += [f"summary:{item.id};supports:{','.join(map(str, item.supporting_memory_ids))}" for item in summaries]
        context = self._context(episodes, semantic, summaries, max_chars=6000)
        if len(context) >= 6000:
            warnings.append("Context was truncated at 6000 characters; narrow the date range to include all evidence.")
        return MemorySearchResult(episodic=episodes, semantic=semantic, summaries=summaries,
            insufficient_context=insufficient, context=context, intent=intent,
            timezone_name=timezone_name, date_start=filters["start"], date_end=filters["end"],
            metrics=metrics, provenance=provenance, warnings=warnings)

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
            details = []
            if item.project: details.append(f"project: {item.project}")
            if item.applications: details.append("apps: " + ", ".join(item.applications[:4]))
            if item.domains: details.append("sites: " + ", ".join(item.domains[:4]))
            suffix = f" [{'; '.join(details)}]" if details else ""
            lines.append(f"[{item.started_at.isoformat()}] {item.category}: {item.description}{suffix} ({round(item.duration_seconds / 60)} min)")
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

