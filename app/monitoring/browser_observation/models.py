"""Browser metadata snapshots and standardized observation events."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import Literal, TypeAlias
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field


class BrowserTabSnapshot(BaseModel):
    model_config = ConfigDict(extra="forbid")

    client_id: UUID
    browser_name: Literal["Chrome", "Edge", "Firefox"]
    state: Literal["active", "unavailable", "excluded"]
    reason: Literal["no_active_tab", "private", "unsupported_page", "excluded_domain"] | None = None
    tab_id: int | None = Field(default=None, ge=0)
    url: str | None = Field(default=None, max_length=8192)
    page_title: str | None = Field(default=None, max_length=2048)


@dataclass(frozen=True, slots=True)
class BrowserIdentifiedEvent:
    browser_name: str
    timestamp: datetime
    event_type: str = "browser_identified"


@dataclass(frozen=True, slots=True)
class BrowserTabSwitchEvent:
    browser_name: str
    previous_tab_id: int
    current_tab_id: int
    url: str
    domain: str
    page_title: str
    timestamp: datetime
    event_type: str = "browser_tab_switch"


@dataclass(frozen=True, slots=True)
class BrowserNavigationEvent:
    browser_name: str
    tab_id: int
    previous_url: str | None
    current_url: str
    domain: str
    page_title: str
    timestamp: datetime
    cause: Literal["initial", "navigation", "tab_switch", "reconnect"]
    event_type: str = "browser_navigation"


@dataclass(frozen=True, slots=True)
class WebsiteUsageSessionEvent:
    browser_name: str
    domain: str
    url: str
    page_title: str
    session_start: datetime
    session_end: datetime
    duration_seconds: float
    end_reason: Literal[
        "site_switch", "no_active_tab", "private_browsing", "excluded_domain", "disconnected", "stopped"
    ]
    event_type: str = "website_usage_session"


BrowserEvent: TypeAlias = (
    BrowserIdentifiedEvent
    | BrowserTabSwitchEvent
    | BrowserNavigationEvent
    | WebsiteUsageSessionEvent
)
