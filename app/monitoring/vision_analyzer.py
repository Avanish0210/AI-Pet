"""Local vision-model analysis for processed screen captures."""

from __future__ import annotations

import base64
import hashlib
import json
import logging
import os
import threading
import time
from dataclasses import asdict, dataclass
from datetime import datetime, timezone
from typing import Callable, Protocol, Sequence
from urllib.parse import urlparse

import httpx

from app.monitoring.image_processing import ProcessedImage
from app.monitoring.ocr_engine import OCRResult

logger = logging.getLogger(__name__)


class VisionAnalysisError(RuntimeError):
    """Base error for vision model requests or response validation."""


class VisionProviderUnavailable(VisionAnalysisError):
    """Raised when the configured vision model cannot be reached or loaded."""


@dataclass(frozen=True, slots=True)
class VisualElement:
    """A visual element identified in the screen image."""

    kind: str
    description: str
    confidence: float
    visible_text: str | None = None


@dataclass(frozen=True, slots=True)
class VisionAnalysisResult:
    """Structured visual interpretation of a single processed monitor frame."""

    monitor_id: int
    captured_at: datetime
    analyzed_at: datetime
    model: str
    screen_type: str
    summary: str
    context: str
    confidence: float
    elements: tuple[VisualElement, ...]
    ocr_context_included: bool

    def to_dict(self) -> dict[str, object]:
        """Return a JSON-serializable result."""

        payload = asdict(self)
        payload["captured_at"] = self.captured_at.isoformat()
        payload["analyzed_at"] = self.analyzed_at.isoformat()
        return payload


class VisionProvider(Protocol):
    """Provider interface for multimodal screen understanding."""

    @property
    def model_name(self) -> str:
        """Configured model identifier."""

    def analyze(self, image_bytes: bytes, prompt: str) -> str:
        """Return a structured JSON string describing the image."""


class OllamaVisionProvider:
    """Call a locally hosted Ollama vision model through its chat API."""

    def __init__(
        self,
        model: str | None = None,
        *,
        base_url: str | None = None,
        timeout_seconds: float | None = None,
        allow_remote: bool = False,
        client: httpx.Client | None = None,
    ) -> None:
        selected_model = (model or os.environ.get("FOCUSPAW_VISION_MODEL", "")).strip()
        if not selected_model:
            raise ValueError(
                "Set model or FOCUSPAW_VISION_MODEL to an installed Ollama vision model. "
                "FocusPaw does not download models automatically."
            )
        base_url = (
            base_url
            or os.environ.get("FOCUSPAW_OLLAMA_BASE_URL", "").strip()
            or os.environ.get("OLLAMA_BASE_URL", "").strip()
            or "http://127.0.0.1:11434"
        )
        if timeout_seconds is None:
            timeout_value = (
                os.environ.get("FOCUSPAW_VISION_TIMEOUT_SECONDS", "").strip()
                or os.environ.get("OLLAMA_VISION_TIMEOUT_SECONDS", "").strip()
                or "300"
            )
            try:
                timeout_seconds = float(timeout_value)
            except ValueError as exc:
                raise ValueError(
                    "FOCUSPAW_VISION_TIMEOUT_SECONDS must be a positive number."
                ) from exc
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be greater than zero")

        parsed_url = urlparse(base_url)
        if parsed_url.scheme not in {"http", "https"} or not parsed_url.netloc:
            raise ValueError("base_url must be an absolute HTTP(S) URL")
        if not allow_remote and parsed_url.hostname not in {
            "localhost",
            "127.0.0.1",
            "::1",
        }:
            raise ValueError(
                "Remote vision endpoints are disabled by default because screenshots "
                "can contain private information. Set allow_remote=True explicitly."
            )

        self._model_name = selected_model
        self.base_url = base_url.rstrip("/")
        self.timeout_seconds = timeout_seconds
        self._client = client or httpx.Client(timeout=timeout_seconds, trust_env=False)
        self._owns_client = client is None

    @property
    def model_name(self) -> str:
        return self._model_name

    def analyze(self, image_bytes: bytes, prompt: str) -> str:
        if not image_bytes:
            raise VisionAnalysisError("Cannot analyze an empty image.")
        image_base64 = base64.b64encode(image_bytes).decode("ascii")
        request_body = {
            "model": self.model_name,
            "messages": [
                {
                    "role": "user",
                    "content": prompt,
                    "images": [image_base64],
                }
            ],
            "format": _VISION_JSON_SCHEMA,
            "stream": False,
            "options": {"temperature": 0, "num_ctx": 8192, "num_predict": 1024},
        }
        try:
            response = self._client.post(
                f"{self.base_url}/api/chat",
                json=request_body,
                timeout=self.timeout_seconds,
            )
        except httpx.TimeoutException as exc:
            raise VisionProviderUnavailable(
                f"Ollama vision request timed out after {self.timeout_seconds:g} seconds."
            ) from exc
        except httpx.HTTPError as exc:
            raise VisionProviderUnavailable("Could not connect to the Ollama service.") from exc

        if response.status_code == 404:
            raise VisionProviderUnavailable(
                f"Ollama could not find model '{self.model_name}'. Install/select a local "
                "vision-capable model; FocusPaw will not download it automatically."
            )
        try:
            response.raise_for_status()
        except httpx.HTTPStatusError as exc:
            try:
                body = response.json()
            except ValueError:
                body = {}
            detail = body.get("error") if isinstance(body, dict) else None
            if isinstance(detail, str):
                detail = " ".join(detail.split())[:300]
            message = f"Ollama vision request failed with HTTP {response.status_code}"
            if detail:
                message = f"{message}: {detail}"
            raise VisionProviderUnavailable(f"{message}.") from exc
        try:
            payload = response.json()
        except ValueError as exc:
            raise VisionAnalysisError("Ollama returned an invalid response.") from exc

        message = payload.get("message")
        content = message.get("content") if isinstance(message, dict) else None
        if not isinstance(content, str) or not content.strip():
            raise VisionAnalysisError("Ollama returned no vision analysis content.")
        return content

    def close(self) -> None:
        """Close the HTTP client when this provider created it."""

        if self._owns_client:
            self._client.close()


class VisionAnalyzer:
    """Combine visual context and OCR while avoiding redundant model calls."""

    def __init__(
        self,
        provider: VisionProvider,
        *,
        minimum_change_ratio: float = 0.02,
        minimum_interval_seconds: float = 10.0,
        max_ocr_characters: int = 4000,
        on_result: Callable[[VisionAnalysisResult], None] | None = None,
    ) -> None:
        if not 0 <= minimum_change_ratio <= 1:
            raise ValueError("minimum_change_ratio must be between 0 and 1")
        if minimum_interval_seconds < 0:
            raise ValueError("minimum_interval_seconds must be zero or greater")
        if max_ocr_characters <= 0:
            raise ValueError("max_ocr_characters must be greater than zero")

        self.provider = provider
        self.minimum_change_ratio = minimum_change_ratio
        self.minimum_interval_seconds = minimum_interval_seconds
        self.max_ocr_characters = max_ocr_characters
        self.on_result = on_result
        self._last_digest_by_monitor: dict[int, str] = {}
        self._last_call_at_by_monitor: dict[int, float] = {}
        self._inflight_monitors: set[int] = set()
        self._lock = threading.Lock()
        self.last_skip_reason: str | None = None

    def analyze(
        self,
        image: ProcessedImage,
        ocr_result: OCRResult | None = None,
        *,
        force: bool = False,
    ) -> VisionAnalysisResult | None:
        """Analyze changed screens and combine OCR text when available.

        Returns ``None`` when duplicate, low-change, rate-limited, or already
        being analyzed. Failed provider calls are not cached, allowing retry.
        """

        if not image.image_bytes:
            raise VisionAnalysisError("Processed image is empty.")
        if ocr_result is not None and ocr_result.monitor_id != image.monitor_id:
            raise ValueError("OCR result monitor_id does not match processed image")

        digest = hashlib.sha256(image.image_bytes).hexdigest()
        now = time.monotonic()
        with self._lock:
            if image.monitor_id in self._inflight_monitors:
                self.last_skip_reason = "analysis_in_progress"
                return None
            if not force and image.changed_ratio < self.minimum_change_ratio:
                self.last_skip_reason = "change_below_threshold"
                return None
            if not force and self._last_digest_by_monitor.get(image.monitor_id) == digest:
                self.last_skip_reason = "duplicate_image"
                return None
            last_call = self._last_call_at_by_monitor.get(image.monitor_id)
            if (
                not force
                and last_call is not None
                and now - last_call < self.minimum_interval_seconds
            ):
                self.last_skip_reason = "minimum_interval"
                return None
            self._inflight_monitors.add(image.monitor_id)
            self.last_skip_reason = None

        prompt = self._build_prompt(ocr_result)
        try:
            parsed = None
            for attempt in range(2):
                raw_response = self.provider.analyze(image.image_bytes, prompt)
                try:
                    parsed = self._parse_response(raw_response)
                    break
                except VisionAnalysisError as exc:
                    if "not valid JSON" not in str(exc) or attempt == 1:
                        raise
                    logger.warning("Vision model returned incomplete JSON; retrying once.")
            result = VisionAnalysisResult(
                monitor_id=image.monitor_id,
                captured_at=image.captured_at,
                analyzed_at=datetime.now(timezone.utc),
                model=self.provider.model_name,
                screen_type=parsed["screen_type"],
                summary=parsed["summary"],
                context=parsed["context"],
                confidence=parsed["confidence"],
                elements=parsed["elements"],
                ocr_context_included=bool(ocr_result and ocr_result.full_text.strip()),
            )
        except VisionAnalysisError:
            raise
        except Exception as exc:
            raise VisionAnalysisError("Vision response could not be validated.") from exc
        finally:
            with self._lock:
                self._inflight_monitors.discard(image.monitor_id)

        with self._lock:
            self._last_digest_by_monitor[image.monitor_id] = digest
            self._last_call_at_by_monitor[image.monitor_id] = time.monotonic()

        if self.on_result is not None:
            try:
                self.on_result(result)
            except Exception:
                logger.exception("Observation processor vision callback failed")
        return result

    def handle_processed_image(
        self,
        image: ProcessedImage,
        ocr_result: OCRResult | None = None,
    ) -> VisionAnalysisResult | None:
        """Convenience method for an image-processing stage callback."""

        return self.analyze(image, ocr_result)

    def reset_monitor(self, monitor_id: int | None = None) -> None:
        """Clear duplicate/cooldown state for a monitor or for all monitors."""

        with self._lock:
            if monitor_id is None:
                self._last_digest_by_monitor.clear()
                self._last_call_at_by_monitor.clear()
            else:
                self._last_digest_by_monitor.pop(monitor_id, None)
                self._last_call_at_by_monitor.pop(monitor_id, None)

    def _build_prompt(self, ocr_result: OCRResult | None) -> str:
        ocr_text = ""
        if ocr_result is not None:
            ocr_text = ocr_result.full_text[: self.max_ocr_characters].strip()
        text_context = (
            f"OCR text extracted from this screen (may contain errors):\n{ocr_text}"
            if ocr_text
            else "No OCR text is available."
        )
        return (
            "Analyze this screenshot as a private desktop activity observation. "
            "Describe visible visual structure beyond transcription: application/interface, "
            "charts, diagrams, images, video, or other meaningful visual elements. "
            "Use the OCR text as supporting context, not as proof of intent. Do not infer "
            "identity, sensitive traits, or unseen actions. Do not claim a task is complete "
            "based only on an open screen. If uncertain, say so and lower confidence. "
            "Return only the requested JSON object.\n\n"
            f"{text_context}"
        )

    @staticmethod
    def _parse_response(raw: str) -> dict[str, object]:
        try:
            payload = json.loads(raw)
        except (TypeError, json.JSONDecodeError) as exc:
            raise VisionAnalysisError("Vision model response was not valid JSON.") from exc
        if not isinstance(payload, dict):
            raise VisionAnalysisError("Vision model response must be a JSON object.")

        screen_type = payload.get("screen_type")
        summary = payload.get("summary")
        context = payload.get("context")
        confidence = payload.get("confidence")
        elements_data = payload.get("elements")
        if screen_type not in _SCREEN_TYPES:
            raise VisionAnalysisError("Vision model returned an unsupported screen_type.")
        if not isinstance(summary, str) or not isinstance(context, str):
            raise VisionAnalysisError("Vision model omitted summary or context text.")
        if not isinstance(confidence, (int, float)) or not 0 <= confidence <= 1:
            raise VisionAnalysisError("Vision confidence must be between 0 and 1.")
        if not isinstance(elements_data, list):
            raise VisionAnalysisError("Vision elements must be a list.")

        elements: list[VisualElement] = []
        for item in elements_data[:30]:
            if not isinstance(item, dict):
                continue
            kind = item.get("kind")
            description = item.get("description")
            element_confidence = item.get("confidence")
            visible_text = item.get("visible_text")
            if kind not in _ELEMENT_TYPES or not isinstance(description, str):
                continue
            if not isinstance(element_confidence, (int, float)) or not 0 <= element_confidence <= 1:
                continue
            if visible_text is not None and not isinstance(visible_text, str):
                visible_text = None
            elements.append(
                VisualElement(
                    kind=kind,
                    description=description[:500],
                    confidence=float(element_confidence),
                    visible_text=visible_text[:300] if visible_text else None,
                )
            )
        return {
            "screen_type": screen_type,
            "summary": summary[:1200],
            "context": context[:1200],
            "confidence": float(confidence),
            "elements": tuple(elements),
        }


_SCREEN_TYPES = {
    "application_ui",
    "code_editor",
    "browser",
    "document",
    "chart",
    "diagram",
    "video",
    "image",
    "desktop",
    "unknown",
}

_ELEMENT_TYPES = {
    "chart",
    "diagram",
    "video",
    "image",
    "application_control",
    "code_region",
    "document_region",
    "other",
}

_VISION_JSON_SCHEMA = {
    "type": "object",
    "properties": {
        "screen_type": {"type": "string", "enum": sorted(_SCREEN_TYPES)},
        "summary": {"type": "string"},
        "context": {"type": "string"},
        "confidence": {"type": "number", "minimum": 0, "maximum": 1},
        "elements": {
            "type": "array",
            "items": {
                "type": "object",
                "properties": {
                    "kind": {"type": "string", "enum": sorted(_ELEMENT_TYPES)},
                    "description": {"type": "string"},
                    "confidence": {"type": "number", "minimum": 0, "maximum": 1},
                    "visible_text": {"type": ["string", "null"]},
                },
                "required": ["kind", "description", "confidence", "visible_text"],
                "additionalProperties": False,
            },
        },
    },
    "required": ["screen_type", "summary", "context", "confidence", "elements"],
    "additionalProperties": False,
}


__all__ = [
    "OllamaVisionProvider",
    "VisionAnalysisError",
    "VisionAnalysisResult",
    "VisionAnalyzer",
    "VisionProvider",
    "VisionProviderUnavailable",
    "VisualElement",
]
