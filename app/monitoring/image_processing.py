"""In-memory screenshot optimization and screen-change filtering."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from datetime import datetime
from io import BytesIO
from typing import Callable, Sequence

import cv2
import numpy as np
from PIL import Image

from app.monitoring.screenshot_capture import ScreenshotFrame

logger = logging.getLogger(__name__)


class ImageProcessingError(RuntimeError):
    """Raised when a screenshot frame cannot be processed."""


@dataclass(frozen=True, slots=True)
class ProcessedImage:
    """Optimized in-memory image ready for OCR or vision analysis."""

    monitor_id: int
    is_primary: bool
    left: int
    top: int
    captured_at: datetime
    width: int
    height: int
    source_width: int
    source_height: int
    mime_type: str
    image_bytes: bytes
    changed_ratio: float


ProcessedHandler = Callable[[ProcessedImage], None]


class ImageProcessingService:
    """Resize screenshots, suppress unchanged frames, and encode in RAM.

    The service retains only a small grayscale comparison image per monitor.
    It never writes source or processed pixels to local storage. Processed PNG
    bytes are returned to the caller or synchronously passed to ``on_processed``.
    """

    def __init__(
        self,
        *,
        max_dimension: int = 1600,
        comparison_size: tuple[int, int] = (320, 180),
        min_changed_ratio: float = 0.01,
        pixel_delta_threshold: int = 18,
        on_processed: ProcessedHandler | None = None,
    ) -> None:
        if max_dimension <= 0:
            raise ValueError("max_dimension must be greater than zero")
        if len(comparison_size) != 2 or min(comparison_size) <= 0:
            raise ValueError("comparison_size dimensions must be greater than zero")
        if not 0 <= min_changed_ratio <= 1:
            raise ValueError("min_changed_ratio must be between 0 and 1")
        if not 0 <= pixel_delta_threshold <= 255:
            raise ValueError("pixel_delta_threshold must be between 0 and 255")

        self.max_dimension = max_dimension
        self.comparison_size = comparison_size
        self.min_changed_ratio = min_changed_ratio
        self.pixel_delta_threshold = pixel_delta_threshold
        self._on_processed = on_processed
        self._last_processed_gray: dict[int, np.ndarray] = {}

    def process_frame(self, frame: ScreenshotFrame) -> ProcessedImage | None:
        """Process one frame, returning ``None`` when it is not a significant change."""

        if frame.width <= 0 or frame.height <= 0:
            raise ImageProcessingError("Frame dimensions must be positive.")
        expected_bytes = frame.width * frame.height * 3
        if len(frame.rgb) != expected_bytes:
            raise ImageProcessingError(
                f"RGB buffer has {len(frame.rgb)} bytes; expected {expected_bytes}."
            )

        try:
            rgb_array = np.frombuffer(frame.rgb, dtype=np.uint8).reshape(
                (frame.height, frame.width, 3)
            )
            gray = cv2.cvtColor(rgb_array, cv2.COLOR_RGB2GRAY)
            comparison_gray = cv2.resize(
                gray,
                self.comparison_size,
                interpolation=cv2.INTER_AREA,
            )

            previous = self._last_processed_gray.get(frame.monitor_id)
            if previous is None:
                changed_ratio = 1.0
            else:
                difference = cv2.absdiff(previous, comparison_gray)
                changed_pixels = cv2.threshold(
                    difference,
                    self.pixel_delta_threshold,
                    255,
                    cv2.THRESH_BINARY,
                )[1]
                changed_ratio = cv2.countNonZero(changed_pixels) / changed_pixels.size
                if changed_ratio < self.min_changed_ratio:
                    return None

            new_width, new_height = self._resized_dimensions(frame.width, frame.height)
            with Image.frombytes("RGB", (frame.width, frame.height), frame.rgb) as source:
                if (new_width, new_height) != source.size:
                    optimized = source.resize(
                        (new_width, new_height),
                        Image.Resampling.LANCZOS,
                    )
                else:
                    optimized = source.copy()

                try:
                    output = BytesIO()
                    optimized.save(output, format="PNG", optimize=True, compress_level=6)
                    image_bytes = output.getvalue()
                    output.close()
                finally:
                    optimized.close()

            # Compare future frames against the last frame sent for OCR/vision,
            # allowing many small changes to accumulate into a significant one.
            self._last_processed_gray[frame.monitor_id] = comparison_gray.copy()
            return ProcessedImage(
                monitor_id=frame.monitor_id,
                is_primary=frame.is_primary,
                left=frame.left,
                top=frame.top,
                captured_at=frame.captured_at,
                width=new_width,
                height=new_height,
                source_width=frame.width,
                source_height=frame.height,
                mime_type="image/png",
                image_bytes=image_bytes,
                changed_ratio=changed_ratio,
            )
        except ImageProcessingError:
            raise
        except Exception as exc:
            raise ImageProcessingError(
                f"Could not process monitor {frame.monitor_id} screenshot."
            ) from exc

    def process_frames(
        self,
        frames: Sequence[ScreenshotFrame],
    ) -> tuple[ProcessedImage, ...]:
        """Process a capture batch and return only changed monitor images."""

        processed: list[ProcessedImage] = []
        for frame in frames:
            image = self.process_frame(frame)
            if image is None:
                continue
            processed.append(image)
            if self._on_processed is not None:
                try:
                    self._on_processed(image)
                except Exception:
                    logger.exception("Processed-image callback failed")
        return tuple(processed)

    def handle_capture(self, frames: tuple[ScreenshotFrame, ...]) -> None:
        """Streaming capture-service callback that minimizes temporary memory."""

        for frame in frames:
            try:
                image = self.process_frame(frame)
            except ImageProcessingError as exc:
                logger.warning("Skipping invalid screenshot frame: %s", exc)
                continue
            if image is None:
                continue
            if self._on_processed is not None:
                try:
                    self._on_processed(image)
                except Exception:
                    logger.exception("Processed-image callback failed")
            # Release each optimized image before processing the next monitor.
            del image

    def reset_monitor(self, monitor_id: int | None = None) -> None:
        """Clear screen-change history for one monitor or for all monitors."""

        if monitor_id is None:
            self._last_processed_gray.clear()
        else:
            self._last_processed_gray.pop(monitor_id, None)

    def _resized_dimensions(self, width: int, height: int) -> tuple[int, int]:
        scale = min(1.0, self.max_dimension / max(width, height))
        return max(1, round(width * scale)), max(1, round(height * scale))


__all__ = ["ImageProcessingError", "ImageProcessingService", "ProcessedImage"]
