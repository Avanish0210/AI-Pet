from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from pathlib import Path
from uuid import uuid4

from fastapi import FastAPI, HTTPException
import pytest
from starlette.requests import Request

from app.monitoring.browser_observation.api import (
    authorize_extension_request,
    create_browser_router,
)
from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.browser_observation.models import (
    BrowserIdentifiedEvent,
    BrowserNavigationEvent,
    BrowserTabSwitchEvent,
    BrowserTabSnapshot,
    WebsiteUsageSessionEvent,
)
from app.monitoring.browser_observation.observer import BrowserObserver
from app.monitoring.browser_observation.url_privacy import (
    is_excluded_domain,
    sanitize_url,
)

BASE_TIME = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


class Clock:
    def __init__(self):
        self.wall = BASE_TIME
        self.monotonic = 100.0

    def now(self):
        return self.wall

    def tick(self, seconds: float):
        self.wall += timedelta(seconds=seconds)
        self.monotonic += seconds


def snapshot(
    client_id: str,
    *,
    tab_id: int = 1,
    url: str = "https://www.example.com/start?keep=1&access_token=should-not-leak#private",
    title: str = "Start page",
    state: str = "active",
    browser: str = "Chrome",
    reason: str | None = None,
) -> BrowserTabSnapshot:
    return BrowserTabSnapshot(
        client_id=client_id,
        browser_name=browser,
        state=state,
        reason=reason,
        tab_id=tab_id if state == "active" else None,
        url=url if state == "active" else None,
        page_title=title if state == "active" else None,
    )


def make_observer(clock: Clock, events: list, **config_overrides) -> BrowserObserver:
    config = BrowserObservationConfig(**config_overrides)
    return BrowserObserver(
        config,
        on_event=events.append,
        wall_clock=clock.now,
        monotonic_clock=lambda: clock.monotonic,
    )


def test_browser_identification_navigation_and_sensitive_url_filtering() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events)

    generated = observer.handle_snapshot(snapshot(client_id))

    assert isinstance(generated[0], BrowserIdentifiedEvent)
    navigation = next(event for event in generated if isinstance(event, BrowserNavigationEvent))
    assert navigation.current_url == "https://www.example.com/start?keep=1"
    assert navigation.domain == "example.com"
    assert navigation.page_title == "Start page"
    assert "should-not-leak" not in repr(generated)
    assert "private" not in repr(generated)
    assert len(events) == len(generated)


def test_duplicate_heartbeats_do_not_generate_duplicate_events() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events)
    observer.handle_snapshot(snapshot(client_id))
    count = len(events)

    clock.tick(5)
    assert observer.handle_snapshot(snapshot(client_id)) == ()
    assert len(events) == count
    assert observer.cumulative_usage_seconds["example.com"] == 5.0


def test_tab_switch_and_navigation_detection_preserves_same_site_session() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events)
    observer.handle_snapshot(snapshot(client_id))
    clock.tick(4)

    switched_same_page = observer.handle_snapshot(snapshot(client_id, tab_id=2))
    assert len(switched_same_page) == 1
    assert isinstance(switched_same_page[0], BrowserTabSwitchEvent)

    clock.tick(1)
    switched = observer.handle_snapshot(
        snapshot(client_id, tab_id=2, url="https://example.com/second", title="Second")
    )
    assert not any(isinstance(event, BrowserTabSwitchEvent) for event in switched)
    assert not any(isinstance(event, WebsiteUsageSessionEvent) for event in switched)
    assert any(
        isinstance(event, BrowserNavigationEvent) and event.cause == "navigation"
        for event in switched
    )
    assert not any(isinstance(event, WebsiteUsageSessionEvent) for event in switched)
    clock.tick(6)
    navigated = observer.handle_snapshot(
        snapshot(client_id, tab_id=2, url="https://example.com/third", title="Third")
    )
    assert len(navigated) == 1
    assert isinstance(navigated[0], BrowserNavigationEvent)
    assert navigated[0].cause == "navigation"


def test_website_sessions_and_duration_use_monotonic_time() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events)
    observer.handle_snapshot(snapshot(client_id))
    clock.tick(12)
    observer.handle_snapshot(
        snapshot(client_id, url="https://example.com/next", title="Next")
    )
    clock.tick(13)
    switched = observer.handle_snapshot(
        snapshot(client_id, url="https://other.example.net/", title="Other")
    )
    ended_example = next(event for event in switched if isinstance(event, WebsiteUsageSessionEvent))
    assert ended_example.domain == "example.com"
    assert ended_example.duration_seconds == 25.0
    assert ended_example.end_reason == "site_switch"

    clock.tick(15)
    ended_other = observer.stop()[0]
    assert ended_other.domain == "other.example.net"
    assert ended_other.duration_seconds == 15.0
    assert observer.cumulative_usage_seconds == {
        "example.com": 25.0,
        "other.example.net": 15.0,
    }


def test_excluded_domains_emit_no_site_metadata_and_end_prior_session() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events, excluded_domains=("private.example",))
    observer.handle_snapshot(snapshot(client_id))
    clock.tick(3)

    generated = observer.handle_snapshot(
        snapshot(client_id, url="https://sub.private.example/secret", title="Secret title")
    )
    assert len(generated) == 1
    assert isinstance(generated[0], WebsiteUsageSessionEvent)
    assert generated[0].end_reason == "excluded_domain"
    assert "private.example" not in repr(generated)
    assert "Secret title" not in repr(generated)


def test_private_or_unavailable_tab_ends_session_without_attributing_gap() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events)
    observer.handle_snapshot(snapshot(client_id))
    clock.tick(7)

    ended = observer.handle_snapshot(
        snapshot(client_id, state="unavailable", reason="private")
    )
    assert len(ended) == 1
    assert isinstance(ended[0], WebsiteUsageSessionEvent)
    assert ended[0].end_reason == "private_browsing"
    assert ended[0].duration_seconds == 7.0


def test_disconnect_timeout_ends_at_last_heartbeat_then_reconnects() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events, stale_timeout_seconds=10)
    observer.handle_snapshot(snapshot(client_id))
    clock.tick(4)
    observer.handle_snapshot(snapshot(client_id))  # Heartbeat renews connection liveness.
    clock.tick(11)

    expired = observer.expire_stale_connections()
    assert len(expired) == 1
    assert expired[0].end_reason == "disconnected"
    assert expired[0].duration_seconds == 4.0  # No disconnected interval is charged.

    clock.tick(2)
    reconnected = observer.handle_snapshot(snapshot(client_id, url="https://example.com/back"))
    assert any(
        isinstance(event, BrowserNavigationEvent) and event.cause == "reconnect"
        for event in reconnected
    )


def test_browser_identification_accepts_extensible_supported_browser_names() -> None:
    clock, events, client_id = Clock(), [], str(uuid4())
    observer = make_observer(clock, events)
    events_from_edge = observer.handle_snapshot(snapshot(client_id, browser="Edge"))
    assert events_from_edge[0].browser_name == "Edge"


def test_url_privacy_filtering_and_domain_exclusion_helpers() -> None:
    sanitized = sanitize_url(
        "https://user:pass@WWW.Example.com:443/path?auth=secret&safe=yes&email=private#fragment"
    )
    assert sanitized == ("https://www.example.com/path?safe=yes", "example.com")
    assert sanitize_url("chrome://settings") is None
    assert is_excluded_domain("a.private.example", ("*.example",))


def test_extension_permissions_are_limited_to_active_tabs_storage_alarms_and_loopback() -> None:
    manifest_path = (
        Path(__file__).resolve().parents[1]
        / "extensions"
        / "chrome-browser-observer"
        / "manifest.json"
    )
    manifest = json.loads(manifest_path.read_text(encoding="utf-8"))

    assert manifest["manifest_version"] == 3
    assert set(manifest["permissions"]) == {"tabs", "storage", "alarms"}
    assert manifest["host_permissions"] == ["http://127.0.0.1:8000/*"]
    assert "content_scripts" not in manifest


def test_http_api_requires_loopback_extension_origin_and_shared_token() -> None:
    config = BrowserObservationConfig(
        extension_id="a" * 32,
        auth_token="secure-test-token-value-that-is-long-enough",
    )
    events = []
    observer = BrowserObserver(config, on_event=events.append)
    app = FastAPI()
    router = create_browser_router(observer, config)
    app.include_router(router)
    route = app.openapi()["paths"]["/api/browser-observation/events"]["post"]
    assert route["responses"]["202"]["description"] == "Successful Response"

    def request(origin: str, host: str) -> Request:
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/api/browser-observation/events",
                "headers": [(b"origin", origin.encode("ascii"))],
                "client": (host, 50000),
                "server": ("127.0.0.1", 8000),
                "scheme": "http",
                "query_string": b"",
            }
        )

    authorize_extension_request(
        request(config.allowed_origin, "127.0.0.1"),
        f"Bearer {config.auth_token}",
        config,
    )
    result = router.routes[0].endpoint(
        snapshot(str(uuid4())),
        request(config.allowed_origin, "127.0.0.1"),
        f"Bearer {config.auth_token}",
    )
    assert result["accepted"] is True
    assert result["events_generated"] == 2
    for origin, host, authorization, status_code in (
        (config.allowed_origin, "127.0.0.1", "Bearer invalid-token", 401),
        ("chrome-extension://" + "b" * 32, "127.0.0.1", f"Bearer {config.auth_token}", 403),
        (config.allowed_origin, "192.168.1.20", f"Bearer {config.auth_token}", 403),
    ):
        with pytest.raises(HTTPException) as error:
            authorize_extension_request(request(origin, host), authorization, config)
        assert error.value.status_code == status_code

    assert observer.handle_snapshot(snapshot(str(uuid4())))


def test_fastapi_composition_root_registers_browser_observation_route() -> None:
    import main

    assert "/api/browser-observation/events" in main.app.openapi()["paths"]

    class ActivityAnalyzer:
        def __init__(self):
            self.received = []

        def process_observation(self, observation):
            self.received.append(observation)

    analyzer = ActivityAnalyzer()
    main.app.state.activity_analyzer = analyzer
    event = BrowserIdentifiedEvent("Chrome", BASE_TIME)
    envelope = main.observation_collector.collect(event)
    assert analyzer.received == [envelope]
    assert envelope.source == "browser"
    main.app.state.activity_analyzer = None
