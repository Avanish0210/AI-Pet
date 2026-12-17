"""Rule-based activity classification with traceable source evidence."""

from __future__ import annotations

import math
import re
from dataclasses import dataclass
from datetime import datetime
from typing import Any

from app.monitoring.activity_analyzer.models import ActivityCategory
from app.monitoring.models.collected_observation import CollectedObservation

_CODE_APPS = (
    "visual studio code", "vscode", "vscodium", "code.exe", "code", "pycharm", "intellij", "webstorm",
    "android studio", "xcode", "eclipse", "visual studio", "rider", "sublime text",
)
_COMMUNICATION_APPS = (
    "slack", "microsoft teams", "teams.exe", "teams", "zoom", "outlook", "thunderbird",
    "discord", "skype", "webex",
)
_DESIGN_APPS = ("figma", "photoshop", "illustrator", "blender", "canva", "indesign", "affinity")
_WRITING_APPS = ("word", "winword", "google docs", "libreoffice writer", "notion", "obsidian")
_MEDIA_APPS = ("vlc", "spotify", "netflix", "media player", "youtube music")
_BROWSER_APPS = ("chrome", "msedge", "firefox", "browser")
_DEV_DOMAINS = (
    "github.com", "gitlab.com", "stackoverflow.com", "pypi.org", "npmjs.com",
    "docs.python.org", "developer.mozilla.org", "learn.microsoft.com",
)
_RESEARCH_DOMAINS = ("wikipedia.org", "arxiv.org", "scholar.google.com")
_CODE_WORDS = re.compile(
    r"\b(def|class|import|from|function|return|const|let|var|interface|async|await|"
    r"select|create table|git commit|npm install|pytest|typescript|javascript|python)\b",
    re.IGNORECASE,
)


@dataclass(frozen=True, slots=True)
class ActivityClassification:
    category: ActivityCategory
    title: str
    description: str
    confidence: float
    applications: tuple[str, ...]
    domains: tuple[str, ...]
    evidence: tuple[str, ...]
    duration_hint_seconds: float = 0.0
    session_start_hint: datetime | None = None


class ActivityClassifier:
    """Classify observed app/screen/browser metadata without generative inference."""

    def classify(self, observation: CollectedObservation) -> ActivityClassification | None:
        payload = observation.payload
        event_type = observation.event_type
        if event_type == "browser_identified":
            return None

        applications = self._applications(payload)
        domains = self._domains(payload)
        screen_type = str(payload.get("screen_type") or "").casefold()
        text_parts = self._screen_text(payload)
        all_text = " ".join(text_parts).casefold()
        app_text = " ".join(applications).casefold()
        domain_text = " ".join(domains).casefold()
        title_text = self._page_or_window_title(payload).casefold()
        evidence: list[str] = []
        scores: dict[ActivityCategory, int] = {}

        def add(category: ActivityCategory, score: int, evidence_text: str) -> None:
            scores[category] = scores.get(category, 0) + score
            evidence.append(evidence_text)

        if any(term in app_text for term in _CODE_APPS):
            add("Development", 4, "code-editor application observed")
        if screen_type in {"code_editor", "code_region"}:
            add("Development", 4, "screen classified as code-focused")
        code_matches = set(_CODE_WORDS.findall(all_text))
        if len(code_matches) >= 2:
            add("Development", 3, "programming syntax or tools visible in screen text")
        if any(domain == candidate or domain.endswith("." + candidate) for domain in domains for candidate in _DEV_DOMAINS):
            add("Development", 3, "programming reference or developer site observed")
        if any(term in all_text for term in ("source code", "code editor", "programming", "software development")):
            add("Development", 2, "screen description indicates software development")

        if any(term in app_text for term in _COMMUNICATION_APPS):
            add("Communication", 4, "communication application observed")
        if any(term in app_text for term in _DESIGN_APPS):
            add("Design", 4, "design application observed")
        if any(term in app_text for term in _WRITING_APPS):
            add("Writing", 3, "writing or note-taking application observed")
        if screen_type in {"video"} or any(term in app_text for term in _MEDIA_APPS):
            add("Media", 4, "media application or video screen observed")
        if any(domain == candidate or domain.endswith("." + candidate) for domain in domains for candidate in _RESEARCH_DOMAINS):
            add("Research", 3, "research reference site observed")
        if any(term in title_text for term in ("search results", "documentation", "research", "wikipedia")):
            add("Research", 2, "page title indicates research or reference material")
        if observation.source == "browser" and not scores:
            add("Browsing", 1, "active browser page observed")
        if any(term in app_text for term in _BROWSER_APPS) and not scores:
            add("Browsing", 1, "browser application observed")
        if screen_type == "document" and not scores:
            add("Writing", 2, "screen classified as a document")
        if screen_type in {"application_ui", "desktop", "unknown"} and not scores:
            add("System", 1, "general application interface observed")

        if not scores:
            if not applications and not domains and observation.source == "screen" and not text_parts:
                return None
            category: ActivityCategory = "Other"
            evidence.append(f"{observation.source} observation received")
            score = 0
        else:
            # Ties prefer more specific work categories over general browsing.
            priority = {
                "Development": 9,
                "Communication": 8,
                "Design": 7,
                "Writing": 6,
                "Media": 5,
                "Research": 4,
                "Browsing": 3,
                "System": 2,
                "Other": 1,
            }
            category = max(scores, key=lambda item: (scores[item], priority[item]))
            score = scores[category]

        context = self._context_label(applications, domains, screen_type)
        title = f"{category}: {context}" if context else f"{category} activity"
        description = self._description(category, evidence)
        confidence = min(0.95, 0.52 + score * 0.075) if score else 0.45
        duration_hint = self._duration_hint(payload)
        start_hint = self._datetime_hint(payload.get("session_start"))
        return ActivityClassification(
            category=category,
            title=title[:200],
            description=description[:2000],
            confidence=confidence,
            applications=tuple(applications),
            domains=tuple(domains),
            evidence=tuple(dict.fromkeys(evidence)),
            duration_hint_seconds=duration_hint,
            session_start_hint=start_hint,
        )

    @staticmethod
    def _applications(payload: dict[str, Any]) -> list[str]:
        found: list[str] = []
        for key in ("application", "current_application"):
            item = payload.get(key)
            if isinstance(item, dict):
                value = item.get("name") or item.get("process_name") or item.get("executable_path")
                if value:
                    name = str(value).strip()
                    name = re.sub(r"\.exe$", "", name, flags=re.IGNORECASE)
                    if name and name not in found:
                        found.append(name[:120])
        return found

    @staticmethod
    def _domains(payload: dict[str, Any]) -> list[str]:
        value = payload.get("domain")
        if not value:
            return []
        return [str(value).strip().casefold()[:255]]

    @staticmethod
    def _page_or_window_title(payload: dict[str, Any]) -> str:
        title = payload.get("page_title")
        if title:
            return str(title)[:512]
        for key in ("application", "current_application"):
            item = payload.get(key)
            if isinstance(item, dict) and item.get("window_title"):
                return str(item["window_title"])[:512]
        return ""

    @staticmethod
    def _screen_text(payload: dict[str, Any]) -> list[str]:
        parts: list[str] = []
        for key in ("ocr_text", "vision_summary", "vision_context"):
            value = payload.get(key)
            if isinstance(value, str) and value:
                parts.append(value[:12000])
        elements = payload.get("vision_elements")
        if isinstance(elements, list):
            for element in elements[:30]:
                if isinstance(element, dict) and element.get("description"):
                    parts.append(str(element["description"])[:500])
        return parts

    @staticmethod
    def _context_label(
        applications: list[str],
        domains: list[str],
        screen_type: str,
    ) -> str:
        if applications:
            return applications[0]
        if domains:
            return domains[0]
        if screen_type:
            return screen_type.replace("_", " ").title()
        return ""

    @staticmethod
    def _description(category: ActivityCategory, evidence: list[str]) -> str:
        descriptions = {
            "Development": "Programming-related work inferred from application, screen, or developer-site evidence.",
            "Research": "Research or reference activity inferred from page and application metadata.",
            "Communication": "Communication activity inferred from the active application metadata.",
            "Writing": "Writing or document activity inferred from the active application or screen.",
            "Design": "Design activity inferred from the active application metadata.",
            "Media": "Media viewing or playback inferred from the active application or screen.",
            "Browsing": "General web browsing observed in the active browser tab.",
            "System": "General desktop application activity observed.",
            "Other": "Activity observed; available metadata did not support a more specific category.",
        }
        detail = "; ".join(dict.fromkeys(evidence[:4]))
        return f"{descriptions[category]} Evidence: {detail}." if detail else descriptions[category]

    @staticmethod
    def _duration_hint(payload: dict[str, Any]) -> float:
        value = payload.get("duration_seconds", 0.0)
        try:
            duration = float(value)
        except (TypeError, ValueError):
            return 0.0
        return duration if math.isfinite(duration) and duration > 0 else 0.0

    @staticmethod
    def _datetime_hint(value: Any) -> datetime | None:
        if isinstance(value, datetime):
            return value if value.tzinfo is not None and value.utcoffset() is not None else None
        if isinstance(value, str):
            try:
                parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
                return parsed if parsed.tzinfo is not None and parsed.utcoffset() is not None else None
            except ValueError:
                return None
        return None


__all__ = ["ActivityClassification", "ActivityClassifier"]
