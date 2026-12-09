from __future__ import annotations

from datetime import datetime, timezone
from io import BytesIO

import numpy as np
import pytest
from PIL import Image

from app.monitoring.image_processing import ImageProcessingError, ImageProcessingService
from app.monitoring.screenshot_capture import ScreenshotFrame


def frame_from_array(
    pixels: np.ndarray,
    *,
    monitor_id: int = 1,
    is_primary: bool = True,
) -> ScreenshotFrame:
    height, width, _ = pixels.shape
    return ScreenshotFrame(
        monitor_id=monitor_id,
        is_primary=is_primary,
        left=0,
        top=0,
        width=width,
        height=height,
        captured_at=datetime.now(timezone.utc),
        rgb=pixels.tobytes(),
    )


def test_first_frame_is_resized_and_encoded_in_memory() -> None:
    pixels = np.zeros((600, 1200, 3), dtype=np.uint8)
    service = ImageProcessingService(max_dimension=800)

    result = service.process_frame(frame_from_array(pixels))

    assert result is not None
    assert (result.width, result.height) == (800, 400)
    assert result.mime_type == "image/png"
    assert result.image_bytes.startswith(b"\x89PNG\r\n\x1a\n")
    with Image.open(BytesIO(result.image_bytes)) as optimized:
        assert optimized.size == (800, 400)


def test_unchanged_frame_is_skipped() -> None:
    pixels = np.full((240, 320, 3), 40, dtype=np.uint8)
    service = ImageProcessingService()
    source = frame_from_array(pixels)

    first = service.process_frame(source)
    duplicate = service.process_frame(source)

    assert first is not None
    assert duplicate is None


def test_significant_screen_change_is_emitted() -> None:
    base = np.zeros((240, 320, 3), dtype=np.uint8)
    changed = base.copy()
    changed[40:180, 50:250] = 255
    service = ImageProcessingService(min_changed_ratio=0.01)

    assert service.process_frame(frame_from_array(base)) is not None
    result = service.process_frame(frame_from_array(changed))

    assert result is not None
    assert result.changed_ratio > 0.01


def test_change_history_is_independent_per_monitor() -> None:
    pixels = np.zeros((240, 320, 3), dtype=np.uint8)
    service = ImageProcessingService()

    primary = service.process_frame(frame_from_array(pixels, monitor_id=1))
    secondary = service.process_frame(
        frame_from_array(pixels, monitor_id=2, is_primary=False)
    )

    assert primary is not None
    assert secondary is not None


def test_processor_callback_receives_only_changed_images() -> None:
    pixels = np.zeros((240, 320, 3), dtype=np.uint8)
    received = []
    service = ImageProcessingService(on_processed=received.append)
    source = frame_from_array(pixels)

    results = service.process_frames((source, source))

    assert len(results) == 1
    assert received == list(results)


def test_processor_callback_failure_is_reported_to_one_shot_caller() -> None:
    def fail(_image):
        raise RuntimeError("observation persistence failed")

    frame = frame_from_array(np.zeros((240, 320, 3), dtype=np.uint8))

    with pytest.raises(RuntimeError, match="persistence failed"):
        ImageProcessingService(on_processed=fail).process_frames((frame,))


def test_invalid_rgb_buffer_raises_clear_error() -> None:
    bad_frame = ScreenshotFrame(
        monitor_id=1,
        is_primary=True,
        left=0,
        top=0,
        width=10,
        height=10,
        captured_at=datetime.now(timezone.utc),
        rgb=b"too short",
    )

    with pytest.raises(ImageProcessingError, match="expected 300"):
        ImageProcessingService().process_frame(bad_frame)


def test_small_change_does_not_write_any_files(tmp_path) -> None:
    base = np.zeros((240, 320, 3), dtype=np.uint8)
    changed = base.copy()
    changed[100, 100] = 255
    service = ImageProcessingService(min_changed_ratio=0.02)

    assert service.process_frame(frame_from_array(base)) is not None
    assert service.process_frame(frame_from_array(changed)) is None
    assert list(tmp_path.iterdir()) == []
