from __future__ import annotations

from dataclasses import replace
from datetime import datetime, timezone

import pytest

from app.monitoring.image_processing import ProcessedImage
from app.monitoring.models.screen_observation import ScreenObservation
from app.monitoring.observation_processor import ObservationProcessor
from app.monitoring.ocr_engine import OCRResult, OCRWord, TextRegion
from app.monitoring.vision_analyzer import VisionAnalysisResult, VisualElement


CAPTURED_AT = datetime(2026, 12, 5, 10, 15, tzinfo=timezone.utc)


def make_image() -> ProcessedImage:
    return ProcessedImage(
        monitor_id=1,
        is_primary=True,
        left=0,
        top=0,
        captured_at=CAPTURED_AT,
        width=800,
        height=450,
        source_width=1920,
        source_height=1080,
        mime_type="image/png",
        image_bytes=b"screen bytes kept in memory",
        changed_ratio=0.24,
    )


def make_ocr(text: str = "FocusPaw activity report") -> OCRResult:
    return OCRResult(
        monitor_id=1,
        is_primary=True,
        captured_at=CAPTURED_AT,
        extracted_at=datetime.now(timezone.utc),
        language="eng",
        engine="TesseractOCRBackend",
        image_width=800,
        image_height=450,
        full_text=text,
        words=(),
        regions=(),
    )


def make_vision() -> VisionAnalysisResult:
    return VisionAnalysisResult(
        monitor_id=1,
        captured_at=CAPTURED_AT,
        analyzed_at=datetime.now(timezone.utc),
        model="fake-vision-model",
        screen_type="application_ui",
        summary="A productivity dashboard with a usage chart.",
        context="The screen displays an activity report.",
        confidence=0.9,
        elements=(
            VisualElement("chart", "A bar chart of activity.", 0.88, "Daily activity"),
        ),
        ocr_context_included=True,
    )


class MemoryRepository:
    def __init__(self) -> None:
        self.records: dict[tuple[int, datetime, str], ScreenObservation] = {}

    def save_if_new(self, observation: ScreenObservation) -> ScreenObservation | None:
        key = (
            observation.monitor_id,
            observation.dedupe_bucket,
            observation.dedupe_fingerprint,
        )
        if key in self.records:
            return None
        self.records[key] = observation
        return observation


def test_processor_structures_combined_ocr_and_vision_and_forwards_once() -> None:
    repository = MemoryRepository()
    forwarded = []
    processor = ObservationProcessor(repository, on_observation=forwarded.append)

    observation = processor.process(make_image(), make_ocr(), make_vision())

    assert isinstance(observation, ScreenObservation)
    assert observation.ocr_text == "FocusPaw activity report"
    assert observation.screen_type == "application_ui"
    assert observation.vision_elements[0].kind == "chart"
    assert observation.capture_metadata["source_width"] == 1920
    assert "image_bytes" not in observation.model_dump()
    assert len(repository.records) == 1
    assert forwarded == [observation]


def test_processor_drops_irrelevant_and_duplicate_observations() -> None:
    repository = MemoryRepository()
    forwarded = []
    processor = ObservationProcessor(repository, on_observation=forwarded.append)
    image = make_image()

    assert processor.process(image, make_ocr("  "), None) is None
    assert processor.process(image, make_ocr(), make_vision()) is not None
    assert processor.process(image, make_ocr(), make_vision()) is None
    assert len(repository.records) == 1
    assert len(forwarded) == 1


def test_processor_accepts_vision_only_screen_with_no_ocr() -> None:
    processor = ObservationProcessor(MemoryRepository())

    observation = processor.process(make_image(), None, make_vision())

    assert observation is not None
    assert observation.ocr_text == ""
    assert observation.vision_summary.startswith("A productivity dashboard")


def test_processor_accepts_long_ocr_word_within_region_limit() -> None:
    text = "x" * 512
    word = OCRWord(
        text=text,
        x=0,
        y=0,
        width=500,
        height=20,
        screen_x=0,
        screen_y=0,
        screen_width=1200,
        screen_height=40,
        confidence=90,
    )
    region = TextRegion(
        text=text,
        x=0,
        y=0,
        width=500,
        height=20,
        screen_x=0,
        screen_y=0,
        screen_width=1200,
        screen_height=40,
        confidence=90,
        words=(word,),
    )
    ocr = replace(make_ocr(text), words=(word,), regions=(region,))
    processor = ObservationProcessor(MemoryRepository())

    observation = processor.process(make_image(), ocr, None)

    assert observation is not None
    assert observation.ocr_regions[0].words[0].text == text


def test_processor_rejects_mismatched_sources() -> None:
    wrong_monitor = replace(make_ocr(), monitor_id=2)
    processor = ObservationProcessor(MemoryRepository())

    with pytest.raises(ValueError, match="monitor"):
        processor.process(make_image(), wrong_monitor, None)


def test_processor_rejects_naive_timestamp() -> None:
    image = replace(make_image(), captured_at=datetime(2026, 12, 5, 10, 15))
    processor = ObservationProcessor(MemoryRepository())

    with pytest.raises(ValueError, match="timezone-aware"):
        processor.process(image, make_ocr(), None)
