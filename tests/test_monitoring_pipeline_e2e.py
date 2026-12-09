from __future__ import annotations

import json
from datetime import datetime, timedelta, timezone
from uuid import uuid4

from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.monitoring.application_observation.config import ApplicationObservationConfig
from app.monitoring.application_observation.models.application_info import ApplicationInfo
from app.monitoring.application_observation.observer import ApplicationObserver
from app.monitoring.browser_observation.api import create_browser_router
from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.browser_observation.observer import BrowserObserver
from app.monitoring.observation_collector import ObservationCollector
from app.monitoring.screen_observer import ScreenObserver
from app.monitoring.screenshot_capture import ScreenshotFrame
from app.monitoring.ocr_engine import OCRResult

NOW = datetime(2026, 12, 10, 0, 0, tzinfo=timezone.utc)


class MemoryRepository:
    def __init__(self) -> None:
        self.records = []

    def save_if_new(self, observation):
        self.records.append(observation)
        return observation


class SyntheticScreenshotBackend:
    def capture_frames(self, captured_at):
        return (
            ScreenshotFrame(
                monitor_id=1,
                is_primary=True,
                left=0,
                top=0,
                width=16,
                height=9,
                captured_at=captured_at,
                rgb=bytes([80, 120, 160]) * (16 * 9),
            ),
        )


class SyntheticOCREngine:
    def process(self, image):
        return OCRResult(
            monitor_id=image.monitor_id,
            is_primary=image.is_primary,
            captured_at=image.captured_at,
            extracted_at=NOW,
            language="eng",
            engine="synthetic-test",
            image_width=image.width,
            image_height=image.height,
            full_text="Synthetic observation text",
            words=(),
            regions=(),
        )


class SyntheticVisionProvider:
    model_name = "synthetic-test"

    def analyze(self, image_bytes, prompt):
        return json.dumps(
            {
                "screen_type": "desktop",
                "summary": "A synthetic desktop frame.",
                "context": "End-to-end pipeline test.",
                "confidence": 0.9,
                "elements": [],
            }
        )


def make_application(name: str, second: int) -> ApplicationInfo:
    return ApplicationInfo(
        name=name,
        process_name=f"{name.casefold()}.exe",
        pid=123,
        executable_path=f"C:\\Apps\\{name.casefold()}.exe",
        window_title=f"{name} window",
        window_handle=123,
        observed_at=NOW + timedelta(seconds=second),
    )


def test_synthetic_screen_capture_persists_then_forwards_structured_record() -> None:
    repository = MemoryRepository()
    forwarded = []
    collector = ObservationCollector(on_activity_analysis=forwarded.append, clock=lambda: NOW)
    observer = ScreenObserver(
        repository,
        backend=SyntheticScreenshotBackend(),
        ocr_engine=SyntheticOCREngine(),
        vision_provider=SyntheticVisionProvider(),
        on_observation=collector.collect,
        max_retries=0,
    )

    try:
        assert observer.capture_once() == 1
    finally:
        observer.close()

    assert len(repository.records) == 1
    assert len(forwarded) == 1
    envelope = forwarded[0]
    assert envelope.source == "screen"
    assert envelope.payload["ocr_text"] == "Synthetic observation text"
    assert envelope.payload["vision_model"] == "synthetic-test"
    assert "image_bytes" not in envelope.payload


def test_application_switch_and_sessions_reach_activity_analysis() -> None:
    applications = iter((make_application("Editor", 0), make_application("Browser", 5)))
    forwarded = []
    collector = ObservationCollector(on_activity_analysis=forwarded.append, clock=lambda: NOW)
    observer = ApplicationObserver(
        collector=type(
            "SequenceCollector",
            (),
            {"get_active_application": lambda _self: next(applications)},
        )(),
        config=ApplicationObservationConfig(),
        on_event=collector.collect,
        monotonic_clock=lambda: 10.0,
    )

    assert observer.poll_once() == ()
    generated = observer.poll_once()
    final_session = observer.stop()

    assert any(event.event_type == "application_switch" for event in generated)
    assert final_session is not None
    assert len(forwarded) == 3
    assert {event.source for event in forwarded} == {"application"}
    assert {event.event_type for event in forwarded} == {
        "application_session",
        "application_switch",
    }


def test_browser_extension_snapshot_http_flow_reaches_activity_analysis() -> None:
    config = BrowserObservationConfig(
        extension_id="a" * 32,
        auth_token="synthetic-test-token-that-is-long-enough",
    )
    forwarded = []
    collector = ObservationCollector(on_activity_analysis=forwarded.append, clock=lambda: NOW)
    observer = BrowserObserver(config, on_event=collector.collect, wall_clock=lambda: NOW)
    api = FastAPI()
    api.include_router(create_browser_router(observer, config))

    with TestClient(
        api,
        base_url="http://127.0.0.1",
        client=("127.0.0.1", 50000),
    ) as client:
        response = client.post(
            "/api/browser-observation/events",
            headers={
                "Origin": config.allowed_origin,
                "Authorization": f"Bearer {config.auth_token}",
            },
            json={
                "client_id": str(uuid4()),
                "browser_name": "Chrome",
                "state": "active",
                "tab_id": 7,
                "url": "https://example.test/work?access_token=must-not-persist",
                "page_title": "Work",
            },
        )

    assert response.status_code == 202
    assert response.json() == {"accepted": True, "events_generated": 2}
    assert len(forwarded) == 2
    assert all(event.source == "browser" for event in forwarded)
    assert "must-not-persist" not in repr(forwarded)
