from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.monitoring.image_processing import ProcessedImage
from app.monitoring.ocr_engine import OCRResult
from app.monitoring.vision_analyzer import (
    OllamaVisionProvider,
    VisionAnalysisError,
    VisionAnalyzer,
    VisionProviderUnavailable,
    VisualElement,
)


def make_image(*, changed_ratio: float = 0.8, image_bytes: bytes = b"png-bytes") -> ProcessedImage:
    return ProcessedImage(
        monitor_id=1,
        is_primary=True,
        left=0,
        top=0,
        captured_at=datetime(2026, 12, 5, 10, tzinfo=timezone.utc),
        width=800,
        height=450,
        source_width=1920,
        source_height=1080,
        mime_type="image/png",
        image_bytes=image_bytes,
        changed_ratio=changed_ratio,
    )


def make_ocr(text: str = "Editor shows a bar chart") -> OCRResult:
    return OCRResult(
        monitor_id=1,
        is_primary=True,
        captured_at=make_image().captured_at,
        extracted_at=datetime.now(timezone.utc),
        language="eng",
        engine="test-ocr",
        image_width=800,
        image_height=450,
        full_text=text,
        words=(),
        regions=(),
    )


def response(**updates) -> str:
    payload = {
        "screen_type": "chart",
        "summary": "A bar chart is visible in an analytics interface.",
        "context": "The screen appears to show a usage report.",
        "confidence": 0.86,
        "elements": [
            {
                "kind": "chart",
                "description": "Bar chart with several categories.",
                "confidence": 0.84,
                "visible_text": "Week 1 Week 2",
            }
        ],
    }
    payload.update(updates)
    return json.dumps(payload)


class FakeVisionProvider:
    model_name = "local-vision-test"

    def __init__(self, content: str | Exception | None = None) -> None:
        self.content = content or response()
        self.calls: list[tuple[bytes, str]] = []

    def analyze(self, image_bytes: bytes, prompt: str) -> str:
        self.calls.append((image_bytes, prompt))
        if isinstance(self.content, Exception):
            raise self.content
        return self.content


def test_vision_receives_image_and_ocr_context_and_returns_structured_result() -> None:
    provider = FakeVisionProvider()
    results = []
    analyzer = VisionAnalyzer(provider, minimum_interval_seconds=0, on_result=results.append)

    result = analyzer.analyze(make_image(), make_ocr())

    assert result is not None
    assert result.screen_type == "chart"
    assert result.elements[0].kind == "chart"
    assert result.ocr_context_included
    assert "Editor shows a bar chart" in provider.calls[0][1]
    assert provider.calls[0][0] == b"png-bytes"
    assert results == [result]


def test_vision_limits_ocr_context_to_fit_configured_model_context() -> None:
    provider = FakeVisionProvider()
    analyzer = VisionAnalyzer(provider, minimum_interval_seconds=0)
    text = "a" * 4000 + "b" * 1000

    analyzer.analyze(make_image(), make_ocr(text))

    assert text[:4000] in provider.calls[0][1]
    assert text[4000:] not in provider.calls[0][1]


def test_duplicate_and_low_change_images_are_skipped() -> None:
    provider = FakeVisionProvider()
    analyzer = VisionAnalyzer(provider, minimum_interval_seconds=0)
    image = make_image()

    assert analyzer.analyze(image) is not None
    assert analyzer.analyze(image) is None
    assert analyzer.last_skip_reason == "duplicate_image"
    assert analyzer.analyze(make_image(changed_ratio=0.001, image_bytes=b"slight")) is None
    assert analyzer.last_skip_reason == "change_below_threshold"
    assert len(provider.calls) == 1


def test_invalid_structured_response_is_rejected() -> None:
    analyzer = VisionAnalyzer(FakeVisionProvider("not-json"), minimum_interval_seconds=0)

    with pytest.raises(VisionAnalysisError, match="valid JSON"):
        analyzer.analyze(make_image())


def test_failed_provider_call_is_not_cached_and_can_retry() -> None:
    provider = FakeVisionProvider(VisionProviderUnavailable("offline"))
    analyzer = VisionAnalyzer(provider, minimum_interval_seconds=0)
    image = make_image()

    with pytest.raises(VisionProviderUnavailable):
        analyzer.analyze(image)

    provider.content = response()
    assert analyzer.analyze(image) is not None


def test_ollama_provider_requires_model_and_rejects_remote_by_default() -> None:
    with pytest.raises(ValueError, match="FOCUSPAW_VISION_MODEL"):
        OllamaVisionProvider(model=" ")
    with pytest.raises(ValueError, match="Remote vision endpoints"):
        OllamaVisionProvider(model="local-vision", base_url="https://example.com")


def test_ollama_provider_sends_base64_image_and_schema() -> None:
    class FakeResponse:
        status_code = 200

        def raise_for_status(self) -> None:
            pass

        def json(self):
            return {"message": {"content": response()}}

    class FakeClient:
        def __init__(self) -> None:
            self.request = None

        def post(self, url, *, json, timeout):
            self.request = (url, json, timeout)
            return FakeResponse()

    client = FakeClient()
    provider = OllamaVisionProvider(model="local-vision", client=client)  # type: ignore[arg-type]

    content = provider.analyze(b"image bytes", "describe screen")

    import base64

    assert json.loads(content)["screen_type"] == "chart"
    assert client.request[0].endswith("/api/chat")
    assert client.request[1]["messages"][0]["images"] == [base64.b64encode(b"image bytes").decode()]
    assert client.request[1]["format"]["type"] == "object"
    assert client.request[1]["options"]["num_ctx"] == 8192


def test_ollama_provider_surfaces_model_runner_error() -> None:
    class FakeClient:
        def post(self, url, *, json, timeout):
            return httpx.Response(
                500,
                json={
                    "error": (
                        "llama-server process has terminated: "
                        "unknown model architecture: 'mllama'"
                    )
                },
                request=httpx.Request("POST", url),
            )

    provider = OllamaVisionProvider(model="local-vision", client=FakeClient())  # type: ignore[arg-type]

    with pytest.raises(
        VisionProviderUnavailable,
        match=r"HTTP 500.*unknown model architecture.*mllama",
    ):
        provider.analyze(b"image bytes", "describe screen")

