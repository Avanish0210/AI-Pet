from __future__ import annotations

import json
from datetime import datetime, timezone
from uuid import uuid4

import pytest
from pydantic import ValidationError

from app.monitoring.application_observation.models.application_event import ApplicationSessionEvent
from app.monitoring.application_observation.models.application_info import ApplicationInfo
from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.browser_observation.models import BrowserNavigationEvent
from app.monitoring.browser_observation.observer import BrowserObserver
from app.monitoring.image_processing import ProcessedImage
from app.monitoring.models.screen_observation import ScreenObservation
from app.monitoring.observation_collector import (
    ObservationCollector,
    UnsupportedObservationError,
)

NOW = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def screen_observation() -> ScreenObservation:
    return ScreenObservation.model_validate(
        {
            "monitor_id": 1,
            "is_primary": True,
            "captured_at": NOW,
            "dedupe_bucket": NOW,
            "dedupe_fingerprint": "a" * 64,
            "source_image_hash": "b" * 64,
            "screen_width": 1280,
            "screen_height": 720,
            "ocr_text": "Structured screen text",
            "vision_summary": "An editor window is open.",
        }
    )


def test_collector_normalizes_all_three_sources_and_forwards_them_in_order() -> None:
    forwarded = []
    observer = ObservationCollector(on_activity_analysis=forwarded.append)
    screen_event = screen_observation()
    app = ApplicationInfo(
        name="Editor",
        process_name="editor.exe",
        pid=22,
        executable_path=r"C:\Apps\editor.exe",
        window_title="Project",
        window_handle=71,
        observed_at=NOW,
    )
    application_event = ApplicationSessionEvent(app, NOW, NOW, 0.0)
    browser_event = BrowserNavigationEvent(
        browser_name="Chrome",
        tab_id=4,
        previous_url=None,
        current_url="https://example.com/",
        domain="example.com",
        page_title="Example",
        timestamp=NOW,
        cause="initial",
    )

    collected = observer.collect_batch([screen_event, application_event, browser_event])

    assert [item.source for item in collected] == ["screen", "application", "browser"]
    assert [item.event_type for item in collected] == [
        "screen_observation",
        "application_session",
        "browser_navigation",
    ]
    assert forwarded == list(collected)
    assert collected[0].payload["ocr_text"] == "Structured screen text"
    assert collected[1].payload["application"]["pid"] == 22
    assert collected[2].payload["domain"] == "example.com"
    assert observer.collected_counts == {"screen": 1, "application": 1, "browser": 1}
    # The common envelope can be passed as JSON to the next processing stage.
    json.dumps([item.model_dump(mode="json") for item in collected])


def test_browser_observer_can_forward_generated_events_to_shared_collector() -> None:
    events = []
    collector = ObservationCollector(on_activity_analysis=events.append)
    browser = BrowserObserver(
        BrowserObservationConfig(),
        on_event=collector.collect,
        wall_clock=lambda: NOW,
        monotonic_clock=lambda: 100.0,
    )

    generated = browser.handle_snapshot(
        {
            "client_id": str(uuid4()),
            "browser_name": "Chrome",
            "state": "active",
            "tab_id": 9,
            "url": "https://docs.example/guide",
            "page_title": "Guide",
        }
    )

    assert len(generated) == 2
    assert [event.source for event in events] == ["browser", "browser"]
    assert [event.event_type for event in events] == ["browser_identified", "browser_navigation"]


def test_collector_rejects_raw_images_and_unknown_event_types() -> None:
    collector = ObservationCollector()
    raw_image = ProcessedImage(
        monitor_id=1,
        is_primary=True,
        left=0,
        top=0,
        captured_at=NOW,
        width=1,
        height=1,
        source_width=1,
        source_height=1,
        mime_type="image/png",
        image_bytes=b"raw pixels",
        changed_ratio=1.0,
    )
    with pytest.raises(UnsupportedObservationError, match="ProcessedImage"):
        collector.collect(raw_image)
    with pytest.raises(UnsupportedObservationError):
        collector.collect({"event_type": "unvalidated"})


def test_collector_requires_timezone_aware_source_timestamps() -> None:
    collector = ObservationCollector()
    app = ApplicationInfo(
        name="Editor",
        process_name="editor.exe",
        pid=22,
        executable_path=None,
        window_title="",
        window_handle=71,
        observed_at=NOW,
    )
    bad_event = ApplicationSessionEvent(
        app,
        NOW.replace(tzinfo=None),
        NOW.replace(tzinfo=None),
        1.0,
    )
    with pytest.raises(ValidationError):
        collector.collect(bad_event)


def test_downstream_handler_failure_does_not_break_observation_producers() -> None:
    def broken_handler(_observation):
        raise RuntimeError("activity analyzer unavailable")

    collector = ObservationCollector(on_activity_analysis=broken_handler)
    result = collector.collect(screen_observation())

    assert result.source == "screen"
    assert collector.collected_counts == {"screen": 1}
