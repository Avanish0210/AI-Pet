"""Validate extension snapshots and emit browser/navigation/usage events."""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Literal

from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.browser_observation.models import (
    BrowserEvent,
    BrowserIdentifiedEvent,
    BrowserNavigationEvent,
    BrowserTabSnapshot,
    BrowserTabSwitchEvent,
    WebsiteUsageSessionEvent,
)
from app.monitoring.browser_observation.url_privacy import (
    is_excluded_domain,
    sanitize_title,
    sanitize_url,
)

logger = logging.getLogger(__name__)
EventHandler = Callable[[BrowserEvent], None]
EndReason = Literal[
    "site_switch", "no_active_tab", "private_browsing", "excluded_domain", "disconnected", "stopped"
]


@dataclass(slots=True)
class _WebsiteSession:
    browser_name: str
    domain: str
    url: str
    page_title: str
    started_at: datetime
    started_monotonic: float


@dataclass(slots=True)
class _ClientState:
    browser_name: str
    identified: bool = False
    active_tab_id: int | None = None
    active_url: str | None = None
    active_domain: str | None = None
    active_title: str = ""
    session: _WebsiteSession | None = None
    last_seen_at: datetime | None = None
    last_seen_monotonic: float | None = None
    disconnected: bool = False


class BrowserObserver:
    """Track metadata snapshots from the authorized extension in memory only."""

    def __init__(
        self,
        config: BrowserObservationConfig | None = None,
        *,
        on_event: EventHandler | None = None,
        wall_clock: Callable[[], datetime] | None = None,
        monotonic_clock: Callable[[], float] = time.monotonic,
    ) -> None:
        self.config = config or BrowserObservationConfig.from_environment()
        self.on_event = on_event
        self._wall_clock = wall_clock or (lambda: datetime.now(timezone.utc))
        self._monotonic_clock = monotonic_clock
        self._clients: dict[str, _ClientState] = {}
        self._cumulative_by_domain: dict[str, float] = {}
        self._lock = threading.RLock()

    @property
    def cumulative_usage_seconds(self) -> dict[str, float]:
        with self._lock:
            totals = dict(self._cumulative_by_domain)
            for state in self._clients.values():
                session = state.session
                if session is not None:
                    elapsed = max(0.0, self._monotonic_clock() - session.started_monotonic)
                    totals[session.domain] = totals.get(session.domain, 0.0) + elapsed
            return totals

    def handle_snapshot(self, value: BrowserTabSnapshot | dict[str, object]) -> tuple[BrowserEvent, ...]:
        """Process one extension snapshot; unchanged heartbeat emits no duplicate events."""

        if not self.config.enabled:
            return ()
        snapshot = value if isinstance(value, BrowserTabSnapshot) else BrowserTabSnapshot.model_validate(value)
        now = self._wall_clock()
        if now.tzinfo is None or now.utcoffset() is None:
            raise ValueError("wall_clock must return a timezone-aware datetime")
        monotonic_now = self._monotonic_clock()
        client_id = str(snapshot.client_id)

        safe_page = None
        if snapshot.state == "active":
            safe_page = sanitize_url(snapshot.url)
            if safe_page is None or snapshot.tab_id is None:
                snapshot = snapshot.model_copy(
                    update={"state": "unavailable", "reason": "unsupported_page", "tab_id": None}
                )
            elif is_excluded_domain(safe_page[1], self.config.excluded_domains):
                snapshot = snapshot.model_copy(
                    update={"state": "excluded", "reason": "excluded_domain", "tab_id": None}
                )

        events: list[BrowserEvent] = []
        with self._lock:
            state = self._clients.get(client_id)
            if state is None:
                state = _ClientState(browser_name=snapshot.browser_name)
                self._clients[client_id] = state
            elif state.browser_name != snapshot.browser_name:
                self._finish_session(state, now, monotonic_now, "disconnected", events)
                state = _ClientState(browser_name=snapshot.browser_name)
                self._clients[client_id] = state

            state.last_seen_at = now
            state.last_seen_monotonic = monotonic_now
            if not state.identified:
                events.append(BrowserIdentifiedEvent(snapshot.browser_name, now))
                state.identified = True

            if snapshot.state != "active" or safe_page is None:
                reason: EndReason = (
                    "excluded_domain"
                    if snapshot.state == "excluded"
                    else "private_browsing"
                    if snapshot.reason == "private"
                    else "no_active_tab"
                )
                self._finish_session(state, now, monotonic_now, reason, events)
                state.active_tab_id = None
                state.active_url = None
                state.active_domain = None
                state.active_title = ""
                state.disconnected = False
            else:
                safe_url, domain = safe_page
                title = sanitize_title(snapshot.page_title)
                previous_tab = state.active_tab_id
                previous_url = state.active_url
                was_disconnected = state.disconnected
                state.disconnected = False

                if previous_tab is not None and previous_tab != snapshot.tab_id:
                    events.append(
                        BrowserTabSwitchEvent(
                            browser_name=snapshot.browser_name,
                            previous_tab_id=previous_tab,
                            current_tab_id=snapshot.tab_id,
                            url=safe_url,
                            domain=domain,
                            page_title=title,
                            timestamp=now,
                        )
                    )

                if previous_url != safe_url:
                    cause = (
                        "reconnect"
                        if was_disconnected
                        else "initial"
                        if previous_url is None
                        else "tab_switch"
                        if previous_tab is not None and previous_tab != snapshot.tab_id
                        else "navigation"
                    )
                    events.append(
                        BrowserNavigationEvent(
                            browser_name=snapshot.browser_name,
                            tab_id=snapshot.tab_id,
                            previous_url=previous_url,
                            current_url=safe_url,
                            domain=domain,
                            page_title=title,
                            timestamp=now,
                            cause=cause,
                        )
                    )

                if state.session is not None and state.session.domain != domain:
                    self._finish_session(state, now, monotonic_now, "site_switch", events)
                if state.session is None:
                    state.session = _WebsiteSession(
                        browser_name=snapshot.browser_name,
                        domain=domain,
                        url=safe_url,
                        page_title=title,
                        started_at=now,
                        started_monotonic=monotonic_now,
                    )
                else:
                    # Keep the latest sanitized page metadata for the eventual session event.
                    state.session.url = safe_url
                    state.session.page_title = title

                state.active_tab_id = snapshot.tab_id
                state.active_url = safe_url
                state.active_domain = domain
                state.active_title = title

            self._emit_all(events)
        return tuple(events)

    def expire_stale_connections(self) -> tuple[WebsiteUsageSessionEvent, ...]:
        """Finalize clients that stopped heartbeating, ending at their last receipt."""

        now_monotonic = self._monotonic_clock()
        events: list[WebsiteUsageSessionEvent] = []
        with self._lock:
            for state in self._clients.values():
                if (
                    state.session is None
                    or state.last_seen_monotonic is None
                    or now_monotonic - state.last_seen_monotonic
                    < self.config.stale_timeout_seconds
                ):
                    continue
                last_seen_at = state.last_seen_at or self._wall_clock()
                self._finish_session(
                    state,
                    last_seen_at,
                    state.last_seen_monotonic,
                    "disconnected",
                    events,
                )
                state.active_tab_id = None
                state.active_url = None
                state.active_domain = None
                state.active_title = ""
                state.disconnected = True
            self._emit_all(events)
        return tuple(events)

    def stop(self) -> tuple[WebsiteUsageSessionEvent, ...]:
        """Finalize all open sessions during orderly backend shutdown."""

        now, monotonic_now = self._wall_clock(), self._monotonic_clock()
        events: list[WebsiteUsageSessionEvent] = []
        with self._lock:
            for state in self._clients.values():
                self._finish_session(state, now, monotonic_now, "stopped", events)
            self._emit_all(events)
        return tuple(events)

    def _finish_session(
        self,
        state: _ClientState,
        ended_at: datetime,
        monotonic_end: float,
        reason: EndReason,
        events: list[WebsiteUsageSessionEvent],
    ) -> None:
        session = state.session
        if session is None:
            return
        duration = max(0.0, monotonic_end - session.started_monotonic)
        events.append(
            WebsiteUsageSessionEvent(
                browser_name=session.browser_name,
                domain=session.domain,
                url=session.url,
                page_title=session.page_title,
                session_start=session.started_at,
                session_end=ended_at,
                duration_seconds=duration,
                end_reason=reason,
            )
        )
        self._cumulative_by_domain[session.domain] = (
            self._cumulative_by_domain.get(session.domain, 0.0) + duration
        )
        state.session = None

    def _emit_all(self, events: list[BrowserEvent]) -> None:
        if self.on_event is None:
            return
        for event in events:
            try:
                self.on_event(event)
            except Exception:
                logger.exception("Browser observation event handler failed")


__all__ = ["BrowserObserver", "EventHandler"]
