"""In-memory OCR for processed screenshot images."""

from __future__ import annotations

import csv
import io
import logging
import os
import re
import shutil
import subprocess
import unicodedata
from collections import OrderedDict
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from pathlib import Path
from typing import Callable, Protocol, Sequence

from app.monitoring.image_processing import ProcessedImage

logger = logging.getLogger(__name__)


class OCRError(RuntimeError):
    """Base error for OCR extraction and result handling."""


class OCRBackendUnavailable(OCRError):
    """Raised when the OCR package or its system engine is unavailable."""


@dataclass(frozen=True, slots=True)
class OCRWordObservation:
    """One OCR word and its bounds in processed-image coordinates."""

    text: str
    x: int
    y: int
    width: int
    height: int
    confidence: float
    block: int = 0
    paragraph: int = 0
    line: int = 0


class OCRBackend(Protocol):
    """Interface for a local OCR engine."""

    def recognize(
        self,
        image_bytes: bytes,
        *,
        language: str,
    ) -> Sequence[OCRWordObservation]:
        """Recognize text and return word-level geometry and confidence."""


class TesseractOCRBackend:
    """Run the Tesseract executable over stdin/stdout without temporary images."""

    def __init__(
        self,
        *,
        page_segmentation_mode: int = 6,
        tesseract_cmd: str | None = None,
        timeout_seconds: float = 30.0,
    ) -> None:
        if page_segmentation_mode < 0 or page_segmentation_mode > 13:
            raise ValueError("page_segmentation_mode must be between 0 and 13")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")
        self.page_segmentation_mode = page_segmentation_mode
        self.tesseract_cmd = tesseract_cmd
        self.timeout_seconds = timeout_seconds

    def recognize(
        self,
        image_bytes: bytes,
        *,
        language: str,
    ) -> Sequence[OCRWordObservation]:
        executable = self._find_executable()
        command = [
            executable,
            "stdin",
            "stdout",
            "-l",
            language,
            "--psm",
            str(self.page_segmentation_mode),
            "tsv",
        ]
        try:
            completed = subprocess.run(
                command,
                input=image_bytes,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                timeout=self.timeout_seconds,
                check=False,
            )
        except subprocess.TimeoutExpired as exc:
            raise OCRError(
                f"Tesseract exceeded the {self.timeout_seconds:g}-second timeout."
            ) from exc
        except OSError as exc:
            raise OCRBackendUnavailable("Tesseract could not be started.") from exc

        if completed.returncode != 0:
            error = completed.stderr.decode("utf-8", errors="replace").strip()
            raise OCRError(
                "Tesseract returned an error" + (f": {error[:300]}" if error else ".")
            )

        words: list[OCRWordObservation] = []
        try:
            rows = csv.DictReader(
                io.StringIO(completed.stdout.decode("utf-8", errors="replace")),
                delimiter="\t",
            )
            for raw in rows:
                if raw.get("level") != "5":
                    continue
                raw_text = raw.get("text", "")
                if not raw_text.strip():
                    continue
                words.append(
                    OCRWordObservation(
                        text=raw_text,
                        x=int(raw["left"]),
                        y=int(raw["top"]),
                        width=int(raw["width"]),
                        height=int(raw["height"]),
                        confidence=float(raw["conf"]),
                        block=int(raw["block_num"]),
                        paragraph=int(raw["par_num"]),
                        line=int(raw["line_num"]),
                    )
                )
        except (KeyError, TypeError, ValueError, csv.Error) as exc:
            raise OCRError("Tesseract returned malformed TSV output.") from exc
        return words

    def _find_executable(self) -> str:
        if self.tesseract_cmd:
            candidate = Path(self.tesseract_cmd)
            if candidate.is_file():
                return str(candidate)
        else:
            candidate_name = shutil.which("tesseract")
            if candidate_name:
                return candidate_name
            for install_root in (
                os.environ.get("ProgramFiles"),
                os.environ.get("ProgramFiles(x86)"),
                os.environ.get("LOCALAPPDATA"),
            ):
                if not install_root:
                    continue
                candidate = Path(install_root) / "Tesseract-OCR" / "tesseract.exe"
                if candidate.is_file():
                    return str(candidate)
        raise OCRBackendUnavailable(
            "Tesseract executable was not found. Install Tesseract OCR and "
            "ensure tesseract.exe is on PATH or set tesseract_cmd."
        )


@dataclass(frozen=True, slots=True)
class OCRWord:
    """Cleaned recognized token with local and desktop coordinates."""

    text: str
    x: int
    y: int
    width: int
    height: int
    screen_x: int
    screen_y: int
    screen_width: int
    screen_height: int
    confidence: float


@dataclass(frozen=True, slots=True)
class TextRegion:
    """A reading-order line/region composed of recognized words."""

    text: str
    x: int
    y: int
    width: int
    height: int
    screen_x: int
    screen_y: int
    screen_width: int
    screen_height: int
    confidence: float
    words: tuple[OCRWord, ...]


@dataclass(frozen=True, slots=True)
class OCRResult:
    """Structured OCR output for one processed monitor image."""

    monitor_id: int
    is_primary: bool
    captured_at: datetime
    extracted_at: datetime
    language: str
    engine: str
    image_width: int
    image_height: int
    full_text: str
    words: tuple[OCRWord, ...]
    regions: tuple[TextRegion, ...]

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable representation of the OCR result."""

        payload = asdict(self)
        payload["captured_at"] = self.captured_at.isoformat()
        payload["extracted_at"] = self.extracted_at.isoformat()
        return payload


ObservationHandler = Callable[[OCRResult], None]


class OCREngine:
    """Extract and structure text from optimized in-memory screenshot images."""

    def __init__(
        self,
        *,
        backend: OCRBackend | None = None,
        language: str = "eng",
        minimum_confidence: float = 35.0,
        on_result: ObservationHandler | None = None,
    ) -> None:
        if not language.strip():
            raise ValueError("language must not be empty")
        if not 0 <= minimum_confidence <= 100:
            raise ValueError("minimum_confidence must be between 0 and 100")

        self.backend = backend or TesseractOCRBackend()
        self.language = language
        self.minimum_confidence = minimum_confidence
        self.on_result = on_result

    def process(self, image: ProcessedImage) -> OCRResult:
        """Run OCR, remove low-confidence noise, and create positioned regions."""

        if not image.image_bytes:
            raise OCRError("Processed image is empty.")
        try:
            observations = self.backend.recognize(
                image.image_bytes,
                language=self.language,
            )
        except OCRError:
            raise
        except Exception as exc:
            raise OCRError("OCR backend failed to process the image.") from exc

        words = self._clean_words(observations, image)
        regions = self._group_regions(words, observations, image)
        result = OCRResult(
            monitor_id=image.monitor_id,
            is_primary=image.is_primary,
            captured_at=image.captured_at,
            extracted_at=datetime.now(timezone.utc),
            language=self.language,
            engine=type(self.backend).__name__,
            image_width=image.width,
            image_height=image.height,
            full_text="\n".join(region.text for region in regions),
            words=words,
            regions=regions,
        )
        if self.on_result is not None:
            try:
                self.on_result(result)
            except Exception:
                logger.exception("Observation processor callback failed")
        return result

    def handle_processed_image(self, image: ProcessedImage) -> None:
        """Image-processing callback; forward structured text to observations."""

        self.process(image)

    def _clean_words(
        self,
        observations: Sequence[OCRWordObservation],
        image: ProcessedImage,
    ) -> tuple[OCRWord, ...]:
        cleaned: list[OCRWord] = []
        for observation in observations:
            text = self._normalize_text(observation.text)
            if not text or observation.confidence < self.minimum_confidence:
                continue
            if observation.width <= 0 or observation.height <= 0:
                continue
            x = max(0, observation.x)
            y = max(0, observation.y)
            right = min(image.width, observation.x + observation.width)
            bottom = min(image.height, observation.y + observation.height)
            width = right - x
            height = bottom - y
            if width <= 0 or height <= 0:
                continue
            cleaned.append(
                OCRWord(
                    text=text,
                    x=x,
                    y=y,
                    width=width,
                    height=height,
                    screen_x=image.left + round(x * image.source_width / image.width),
                    screen_y=image.top + round(y * image.source_height / image.height),
                    screen_width=round(width * image.source_width / image.width),
                    screen_height=round(height * image.source_height / image.height),
                    confidence=round(observation.confidence, 2),
                )
            )
        return tuple(cleaned)

    def _group_regions(
        self,
        words: tuple[OCRWord, ...],
        observations: Sequence[OCRWordObservation],
        image: ProcessedImage,
    ) -> tuple[TextRegion, ...]:
        # Tesseract delivers observations and word boxes in reading order. Match
        # surviving words by normalized text/geometry, retaining line grouping.
        groups: OrderedDict[tuple[int, int, int], list[OCRWord]] = OrderedDict()
        remaining = list(words)
        for observation in observations:
            normalized = self._normalize_text(observation.text)
            if not normalized or observation.confidence < self.minimum_confidence:
                continue
            match_index = next(
                (
                    index
                    for index, word in enumerate(remaining)
                    if word.text == normalized
                    and word.x == max(0, observation.x)
                    and word.y == max(0, observation.y)
                ),
                None,
            )
            if match_index is None:
                continue
            word = remaining.pop(match_index)
            key = (observation.block, observation.paragraph, observation.line)
            groups.setdefault(key, []).append(word)

        regions: list[TextRegion] = []
        for line_words in groups.values():
            left = min(word.x for word in line_words)
            top = min(word.y for word in line_words)
            right = max(word.x + word.width for word in line_words)
            bottom = max(word.y + word.height for word in line_words)
            source_left = min(word.screen_x for word in line_words)
            source_top = min(word.screen_y for word in line_words)
            source_right = max(
                word.screen_x + word.screen_width for word in line_words
            )
            source_bottom = max(
                word.screen_y + word.screen_height for word in line_words
            )
            regions.append(
                TextRegion(
                    text=" ".join(word.text for word in line_words),
                    x=left,
                    y=top,
                    width=right - left,
                    height=bottom - top,
                    screen_x=source_left,
                    screen_y=source_top,
                    screen_width=source_right - source_left,
                    screen_height=source_bottom - source_top,
                    confidence=round(
                        sum(word.confidence for word in line_words) / len(line_words),
                        2,
                    ),
                    words=tuple(line_words),
                )
            )
        return tuple(regions)

    @staticmethod
    def _normalize_text(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", text)
        normalized = "".join(
            character
            for character in normalized
            if unicodedata.category(character)[0] != "C"
        )
        return re.sub(r"\s+", " ", normalized).strip()


__all__ = [
    "OCRBackend",
    "OCRBackendUnavailable",
    "OCREngine",
    "OCRError",
    "OCRResult",
    "OCRWord",
    "OCRWordObservation",
    "TextRegion",
    "TesseractOCRBackend",
]
