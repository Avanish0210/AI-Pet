"""Combine OCR/vision outputs into validated, deduplicated observations."""

from __future__ import annotations

import hashlib
import json
import logging
import math
import re
import unicodedata
from dataclasses import asdict
from datetime import datetime, timezone
from typing import Callable, Protocol

from app.monitoring.image_processing import ProcessedImage
from app.monitoring.models.screen_observation import ScreenObservation
from app.monitoring.ocr_engine import OCREngine, OCRResult
from app.monitoring.vision_analyzer import (
    VisionAnalysisError,
    VisionAnalysisResult,
    VisionAnalyzer,
)

logger = logging.getLogger(__name__)


class ObservationRepository(Protocol):
    def save_if_new(self, observation: ScreenObservation) -> ScreenObservation | None:
        """Persist a record, returning ``None`` if it is a duplicate."""


ObservationHandler = Callable[[ScreenObservation], None]


class ObservationProcessor:
    """Build and store screen observations for downstream activity analysis."""

    def __init__(
        self,
        repository: ObservationRepository,
        *,
        ocr_engine: OCREngine | None = None,
        vision_analyzer: VisionAnalyzer | None = None,
        on_observation: ObservationHandler | None = None,
        dedupe_window_seconds: int = 60,
        minimum_vision_confidence: float = 0.35,
    ) -> None:
        if dedupe_window_seconds <= 0:
            raise ValueError("dedupe_window_seconds must be greater than zero")
        if not 0 <= minimum_vision_confidence <= 1:
            raise ValueError("minimum_vision_confidence must be between 0 and 1")
        self.repository = repository
        self.ocr_engine = ocr_engine
        self.vision_analyzer = vision_analyzer
        self.on_observation = on_observation
        self.dedupe_window_seconds = dedupe_window_seconds
        self.minimum_vision_confidence = minimum_vision_confidence

    def handle_processed_image(self, image: ProcessedImage) -> ScreenObservation | None:
        """Full pipeline callback for ImageProcessingService.

        OCR is required for this convenience pipeline; vision analysis is
        optional so meaningful OCR observations are retained if Ollama is
        unavailable or rate-limited.
        """

        if self.ocr_engine is None:
            raise RuntimeError("Configure an OCREngine before handling processed images")
        ocr_result = self.ocr_engine.process(image)
        vision_result = None
        if self.vision_analyzer is not None:
            try:
                vision_result = self.vision_analyzer.analyze(image, ocr_result)
            except VisionAnalysisError:
                logger.exception("Vision analysis failed; continuing with OCR observation")
        return self.process(image, ocr_result, vision_result)

    def process(
        self,
        image: ProcessedImage,
        ocr_result: OCRResult | None,
        vision_result: VisionAnalysisResult | None,
    ) -> ScreenObservation | None:
        """Validate, deduplicate, persist, and forward one meaningful observation.

        Returns ``None`` for irrelevant or duplicate screen content. Image pixel
        bytes are represented only by a hash and never written to PostgreSQL.
        """

        self._validate_source_consistency(image, ocr_result, vision_result)
        ocr_text = ocr_result.full_text.strip() if ocr_result else ""
        meaningful_ocr = self._meaningful_text(ocr_text)
        meaningful_vision = bool(
            vision_result
            and vision_result.confidence >= self.minimum_vision_confidence
            and (
                vision_result.summary.strip()
                or vision_result.elements
            )
        )
        if not meaningful_ocr and not meaningful_vision:
            return None

        dedupe_content = {
            "monitor_id": image.monitor_id,
            "ocr_text": self._normalize_for_fingerprint(ocr_text),
            "screen_type": vision_result.screen_type if vision_result else None,
            "vision_summary": self._normalize_for_fingerprint(
                vision_result.summary if vision_result else ""
            ),
            "vision_context": self._normalize_for_fingerprint(
                vision_result.context if vision_result else ""
            ),
            "visual_elements": [
                {
                    "kind": element.kind,
                    "description": self._normalize_for_fingerprint(element.description),
                    "visible_text": self._normalize_for_fingerprint(element.visible_text or ""),
                }
                for element in (vision_result.elements if vision_result else ())
            ],
        }
        fingerprint = hashlib.sha256(
            json.dumps(dedupe_content, sort_keys=True, separators=(",", ":")).encode("utf-8")
        ).hexdigest()
        source_image_hash = hashlib.sha256(image.image_bytes).hexdigest()
        dedupe_bucket = self._dedupe_bucket(image.captured_at)

        words = ocr_result.words if ocr_result else ()
        average_ocr_confidence = (
            sum(word.confidence for word in words) / len(words) if words else None
        )
        observation = ScreenObservation.model_validate(
            {
                "monitor_id": image.monitor_id,
                "is_primary": image.is_primary,
                "captured_at": image.captured_at,
                "dedupe_bucket": dedupe_bucket,
                "dedupe_fingerprint": fingerprint,
                "source_image_hash": source_image_hash,
                "screen_width": image.width,
                "screen_height": image.height,
                "screen_type": vision_result.screen_type if vision_result else None,
                "ocr_language": ocr_result.language if ocr_result else None,
                "ocr_engine": ocr_result.engine if ocr_result else None,
                "ocr_text": ocr_text,
                "ocr_confidence": average_ocr_confidence,
                "ocr_regions": [asdict(region) for region in ocr_result.regions]
                if ocr_result
                else [],
                "vision_summary": vision_result.summary if vision_result else None,
                "vision_context": vision_result.context if vision_result else None,
                "vision_confidence": vision_result.confidence if vision_result else None,
                "vision_model": vision_result.model if vision_result else None,
                "vision_elements": [asdict(element) for element in vision_result.elements]
                if vision_result
                else [],
                "capture_metadata": {
                    "source_width": image.source_width,
                    "source_height": image.source_height,
                    "monitor_left": image.left,
                    "monitor_top": image.top,
                    "change_ratio": image.changed_ratio,
                    "mime_type": image.mime_type,
                    "ocr_context_included_in_vision": bool(
                        vision_result and vision_result.ocr_context_included
                    ),
                },
            }
        )

        persisted = self.repository.save_if_new(observation)
        if persisted is None:
            return None
        if self.on_observation is not None:
            try:
                self.on_observation(persisted)
            except Exception:
                logger.exception("Activity Analyzer observation callback failed")
        return persisted

    def _dedupe_bucket(self, captured_at: datetime) -> datetime:
        timestamp = captured_at.astimezone(timezone.utc).timestamp()
        bucket_timestamp = (
            math.floor(timestamp / self.dedupe_window_seconds) * self.dedupe_window_seconds
        )
        return datetime.fromtimestamp(bucket_timestamp, tz=timezone.utc)

    @staticmethod
    def _validate_source_consistency(
        image: ProcessedImage,
        ocr_result: OCRResult | None,
        vision_result: VisionAnalysisResult | None,
    ) -> None:
        if image.monitor_id < 1:
            raise ValueError("monitor_id must be positive")
        if min(image.width, image.height, image.source_width, image.source_height) <= 0:
            raise ValueError("Processed image dimensions must be positive")
        if not math.isfinite(image.changed_ratio) or not 0 <= image.changed_ratio <= 1:
            raise ValueError("changed_ratio must be a finite value between 0 and 1")
        if image.captured_at.tzinfo is None or image.captured_at.utcoffset() is None:
            raise ValueError("Processed image timestamp must be timezone-aware")
        if ocr_result is not None:
            if ocr_result.monitor_id != image.monitor_id:
                raise ValueError("OCR result monitor does not match processed image")
            if ocr_result.captured_at != image.captured_at:
                raise ValueError("OCR result timestamp does not match processed image")
            if (ocr_result.image_width, ocr_result.image_height) != (image.width, image.height):
                raise ValueError("OCR result dimensions do not match processed image")
        if vision_result is not None:
            if vision_result.monitor_id != image.monitor_id:
                raise ValueError("Vision result monitor does not match processed image")
            if vision_result.captured_at != image.captured_at:
                raise ValueError("Vision result timestamp does not match processed image")

    @staticmethod
    def _meaningful_text(text: str) -> bool:
        normalized = re.sub(r"\s+", " ", text).strip()
        alphanumeric_count = sum(character.isalnum() for character in normalized)
        return alphanumeric_count >= 3

    @staticmethod
    def _normalize_for_fingerprint(text: str) -> str:
        normalized = unicodedata.normalize("NFKC", text or "")
        normalized = " ".join(normalized.casefold().split())
        return normalized[:10_000]


__all__ = ["ObservationProcessor", "ObservationRepository"]
