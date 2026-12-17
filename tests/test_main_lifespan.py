from __future__ import annotations

from datetime import datetime, timezone

from fastapi.testclient import TestClient

import main
from app.monitoring.application_observation.models.application_event import WindowChangeEvent
from app.monitoring.application_observation.models.application_info import ApplicationInfo
from app.monitoring.browser_observation.models import BrowserIdentifiedEvent
from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.models.screen_observation import ScreenObservation

NOW = datetime(2026, 12, 14, 0, 0, tzinfo=timezone.utc)


def _screen_observation() -> ScreenObservation:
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
            "ocr_text": "Screen observer test",
        }
    )


def test_lifespan_wires_and_stops_screen_and_application_observers(monkeypatch) -> None:
    class ActivityAnalyzer:
        def __init__(self) -> None:
            self.received = []

        def process_observation(self, observation) -> None:
            self.received.append(observation)

        def close(self) -> None:
            pass

    class FakeApplicationObserver:
        def __init__(self, *, config, on_event) -> None:
            self.config = config
            self.on_event = on_event
            self.started = False
            self.stopped = False

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            self.stopped = True

    class FakeScreenObserver:
        def __init__(self, on_observation) -> None:
            self.on_observation = on_observation
            self.started = False
            self.closed = False

        @classmethod
        def from_environment(cls, *, on_observation):
            observer = cls(on_observation)
            created.append(observer)
            return observer

        def start(self) -> None:
            self.started = True

        def close(self) -> None:
            self.closed = True

    created = []
    monkeypatch.setattr(main, "ApplicationObserver", FakeApplicationObserver)
    monkeypatch.setattr(main, "ScreenObserver", FakeScreenObserver)
    monkeypatch.setenv("ENABLE_SCREENSHOTS", "true")
    monkeypatch.setenv("FOCUSPAW_APPLICATION_OBSERVATION_ENABLED", "true")
    analyzer = ActivityAnalyzer()
    main.app.state.activity_analyzer = analyzer

    try:
        with TestClient(main.app):
            application_observer = main.app.state.application_observer
            screen_observer = main.app.state.screen_observer
            assert application_observer.started
            assert screen_observer.started
            assert created == [screen_observer]

            app_info = ApplicationInfo(
                name="Editor",
                process_name="editor.exe",
                pid=123,
                executable_path=None,
                window_title="Project",
                window_handle=1,
                observed_at=NOW,
            )
            application_observer.on_event(
                WindowChangeEvent(app_info, None, 1, "", "Project", NOW)
            )
            screen_observer.on_observation(_screen_observation())
            main.browser_observer.on_event(BrowserIdentifiedEvent("Chrome", NOW))

        assert application_observer.stopped
        assert screen_observer.closed
        assert [event.source for event in analyzer.received] == [
            "application",
            "screen",
            "browser",
        ]
    finally:
        main.app.state.activity_analyzer = None


def test_lifespan_keeps_screen_capture_disabled_by_default(monkeypatch) -> None:
    class FakeApplicationObserver:
        def __init__(self, *, config, on_event) -> None:
            self.started = False

        def start(self) -> None:
            self.started = True

        def stop(self) -> None:
            pass

    class UnexpectedScreenObserver:
        @classmethod
        def from_environment(cls, *, on_observation):
            raise AssertionError("Screen observer must not start when capture is disabled.")

    monkeypatch.setattr(main, "ApplicationObserver", FakeApplicationObserver)
    monkeypatch.setattr(main, "ScreenObserver", UnexpectedScreenObserver)
    monkeypatch.setenv("ENABLE_SCREENSHOTS", "false")
    # Do not let a developer's local .env turn this unit test into a live DB startup.
    monkeypatch.setenv("DATABASE_URL", "")
    monkeypatch.setattr(main, "browser_config", BrowserObservationConfig(enabled=False))

    with TestClient(main.app):
        assert main.app.state.application_observer.started
        assert main.app.state.screen_observer is None

    assert main.app.state.application_observer is None
