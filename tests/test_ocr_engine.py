from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO
from typing import Sequence

import pytest
from PIL import Image
from subprocess import CompletedProcess

from app.monitoring.image_processing import ProcessedImage
from app.monitoring.ocr_engine import (
    OCREngine,
    OCRBackendUnavailable,
    OCRError,
    OCRWordObservation,
    TesseractOCRBackend,
)
import app.monitoring.ocr_engine as ocr_module


def make_image() -> ProcessedImage:
    return ProcessedImage(
        monitor_id=2,
        is_primary=False,
        left=1920,
        top=0,
        captured_at=datetime(2026, 12, 3, 12, tzinfo=timezone.utc),
        width=800,
        height=600,
        source_width=1600,
        source_height=1200,
        mime_type="image/png",
        image_bytes=b"in-memory-png",
        changed_ratio=0.12,
    )


class FakeOCRBackend:
    def __init__(self, words: Sequence[OCRWordObservation]) -> None:
        self.words = words
        self.received_bytes: bytes | None = None
        self.received_language: str | None = None

    def recognize(self, image_bytes: bytes, *, language: str) -> Sequence[OCRWordObservation]:
        self.received_bytes = image_bytes
        self.received_language = language
        return self.words


def test_extracts_words_groups_lines_and_preserves_positions() -> None:
    backend = FakeOCRBackend(
        [
            OCRWordObservation("  Hello\x00 ", 10, 20, 40, 15, 92, 1, 1, 1),
            OCRWordObservation("world", 55, 20, 45, 15, 88, 1, 1, 1),
            OCRWordObservation("ignored", 10, 50, 45, 15, 12, 1, 1, 2),
            OCRWordObservation("second", 10, 50, 45, 15, 85, 1, 1, 2),
        ]
    )
    engine = OCREngine(backend=backend, minimum_confidence=35)

    result = engine.process(make_image())

    assert result.full_text == "Hello world\nsecond"
    assert len(result.words) == 3
    assert len(result.regions) == 2
    assert result.regions[0].text == "Hello world"
    assert (result.words[0].x, result.words[0].y) == (10, 20)
    assert (result.words[0].screen_x, result.words[0].screen_y) == (1940, 40)
    assert (result.words[0].screen_width, result.words[0].screen_height) == (80, 30)
    assert backend.received_bytes == b"in-memory-png"
    assert backend.received_language == "eng"


def test_result_can_be_forwarded_to_observation_processor() -> None:
    received = []
    backend = FakeOCRBackend(
        [OCRWordObservation("FocusPaw", 5, 5, 80, 20, 99, 1, 1, 1)]
    )
    engine = OCREngine(backend=backend, on_result=received.append)

    engine.handle_processed_image(make_image())

    assert len(received) == 1
    assert received[0].full_text == "FocusPaw"


def test_noise_and_invalid_boxes_are_removed() -> None:
    backend = FakeOCRBackend(
        [
            OCRWordObservation("   ", 1, 1, 20, 10, 99),
            OCRWordObservation("outside", 900, 700, 20, 10, 99),
            OCRWordObservation("useful", 1, 1, 40, 10, 90),
        ]
    )

    result = OCREngine(backend=backend).process(make_image())

    assert result.full_text == "useful"
    assert len(result.words) == 1


def test_zero_confidence_or_empty_backend_result_yields_empty_text() -> None:
    engine = OCREngine(backend=FakeOCRBackend([]))

    result = engine.process(make_image())

    assert result.full_text == ""
    assert result.words == ()
    assert result.regions == ()


def test_backend_failures_are_reported_as_ocr_errors() -> None:
    class BrokenBackend:
        def recognize(self, _image_bytes: bytes, *, language: str):
            raise RuntimeError("engine failure")

    with pytest.raises(OCRError, match="backend failed"):
        OCREngine(backend=BrokenBackend()).process(make_image())


def test_result_dictionary_serializes_timestamps() -> None:
    result = OCREngine(backend=FakeOCRBackend([])).process(make_image())

    payload = result.to_dict()

    assert payload["captured_at"] == "2026-12-03T12:00:00+00:00"
    assert isinstance(payload["extracted_at"], str)


def test_tesseract_missing_executable_has_actionable_error() -> None:
    with pytest.raises(OCRBackendUnavailable, match="Install Tesseract OCR"):
        TesseractOCRBackend(
            tesseract_cmd=r"C:\missing-focuspaw-test\tesseract.exe"
        ).recognize(b"in-memory-png", language="eng")


def test_tesseract_tsv_parser_uses_memory_pipe(monkeypatch) -> None:
    tsv = (
        "level\tpage_num\tblock_num\tpar_num\tline_num\tword_num\tleft\t"
        "top\twidth\theight\tconf\ttext\n"
        "5\t1\t2\t1\t3\t1\t10\t20\t40\t15\t91.5\tFocusPaw\n"
    ).encode()
    calls = []

    def fake_run(command, **kwargs):
        calls.append((command, kwargs))
        return CompletedProcess(command, 0, stdout=tsv, stderr=b"")

    monkeypatch.setattr(ocr_module.shutil, "which", lambda _name: "tesseract")
    monkeypatch.setattr(ocr_module.subprocess, "run", fake_run)

    words = TesseractOCRBackend().recognize(b"png bytes", language="eng")

    assert len(words) == 1
    assert words[0].text == "FocusPaw"
    assert words[0].confidence == 91.5
    assert calls[0][1]["input"] == b"png bytes"
    assert calls[0][1]["stdout"] == ocr_module.subprocess.PIPE
    assert "stdin" in calls[0][0]


def test_tesseract_discovers_standard_windows_install_location(monkeypatch, tmp_path) -> None:
    tesseract_dir = tmp_path / "Tesseract-OCR"
    tesseract_dir.mkdir()
    executable = tesseract_dir / "tesseract.exe"
    executable.write_bytes(b"test")
    monkeypatch.setattr(ocr_module.shutil, "which", lambda _name: None)
    monkeypatch.setenv("ProgramFiles", str(tmp_path))
    monkeypatch.delenv("ProgramFiles(x86)", raising=False)
    monkeypatch.delenv("LOCALAPPDATA", raising=False)

    assert TesseractOCRBackend()._find_executable() == str(executable)
