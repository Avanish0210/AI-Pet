from __future__ import annotations

import json
from datetime import datetime, timezone
from types import SimpleNamespace

from app.monitoring.ocr_engine import OCRResult
from app.monitoring.screenshot_capture import ScreenshotFrame
from app.monitoring.screen_observer import ScreenObserver
import app.monitoring.screen_observer as screen_observer_module


class FakeCaptureBackend:
    def __init__(self) -> None:
        self.calls = 0

    def capture_frames(self, captured_at: datetime) -> tuple[ScreenshotFrame, ...]:
        self.calls += 1
        return (
            ScreenshotFrame(
                monitor_id=1,
                is_primary=True,
                left=0,
                top=0,
                width=80,
                height=45,
                captured_at=captured_at,
                rgb=bytes([80, 120, 160]) * (80 * 45),
            ),
        )


class FakeOCREngine:
    def process(self, image):
        return OCRResult(
            monitor_id=image.monitor_id,
            is_primary=image.is_primary,
            captured_at=image.captured_at,
            extracted_at=datetime.now(timezone.utc),
            language="eng",
            engine="fake-ocr",
            image_width=image.width,
            image_height=image.height,
            full_text="Screen observer integration test",
            words=(),
            regions=(),
        )


class FakeVisionProvider:
    model_name = "fake-vision"

    def analyze(self, image_bytes: bytes, prompt: str) -> str:
        return json.dumps(
            {
                "screen_type": "desktop",
                "summary": "A desktop screen is visible.",
                "context": "Pipeline connection test.",
                "confidence": 0.8,
                "elements": [],
            }
        )


class MemoryRepository:
    def __init__(self) -> None:
        self.records = []

    def save_if_new(self, observation):
        self.records.append(observation)
        return observation


def test_screen_observer_connects_capture_processing_ocr_vision_and_storage() -> None:
    backend = FakeCaptureBackend()
    repository = MemoryRepository()
    forwarded = []
    observer = ScreenObserver(
        repository,
        backend=backend,
        ocr_engine=FakeOCREngine(),
        vision_provider=FakeVisionProvider(),
        on_observation=forwarded.append,
        max_retries=0,
    )
    try:
        assert observer.capture_once() == 1
        assert backend.calls == 1
        assert len(repository.records) == 1
        result = repository.records[0]
        assert result.ocr_text == "Screen observer integration test"
        assert result.vision_model == "fake-vision"
        assert result.vision_summary == "A desktop screen is visible."
        assert forwarded == [result]
    finally:
        observer.close()


def test_environment_observer_closes_owned_vision_and_repository(monkeypatch) -> None:
    class OwnedVisionProvider(FakeVisionProvider):
        def __init__(self, model):
            self.model_name = model
            self.closed = False

        def close(self):
            self.closed = True

    class OwnedRepository(MemoryRepository):
        def __init__(self):
            super().__init__()
            self.closed = False

        def close(self):
            self.closed = True

    repository = OwnedRepository()
    providers = []

    def create_provider(model):
        provider = OwnedVisionProvider(model)
        providers.append(provider)
        return provider

    monkeypatch.setenv("FOCUSPAW_VISION_MODEL", "test-vision")
    monkeypatch.setattr(
        screen_observer_module,
        "PostgresScreenObservationRepository",
        SimpleNamespace(from_environment=lambda: repository),
    )
    monkeypatch.setattr(screen_observer_module, "OllamaVisionProvider", create_provider)

    observer = ScreenObserver.from_environment()
    observer.close()
    observer.close()

    assert providers[0].closed
    assert repository.closed
