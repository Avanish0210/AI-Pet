"""Opt-in, in-memory desktop screenshot capture.

Captured frames are handed to an optional callback and are never written to
disk by this module. Construction and import do not start screen capture.
"""

from __future__ import annotations

import logging
import threading
import time
from dataclasses import dataclass
from datetime import datetime, timezone
from typing import Callable, Protocol

import numpy as np
from PIL import Image

logger = logging.getLogger(__name__)


class ScreenshotCaptureError(RuntimeError):
    """Base error for screenshot capture failures."""


class ScreenshotBackendUnavailable(ScreenshotCaptureError):
    """Raised when the optional screen-capture dependency is unavailable."""


class ScreenshotCapturePausedError(ScreenshotCaptureError):
    """Raised when a one-shot capture is requested while capture is paused."""


@dataclass(frozen=True, slots=True)
class ScreenshotFrame:
    """One monitor's RGB pixels and geometry, held in memory only."""

    monitor_id: int
    is_primary: bool
    left: int
    top: int
    width: int
    height: int
    captured_at: datetime
    rgb: bytes


class ScreenshotBackend(Protocol):
    """Interface implemented by an in-memory screenshot backend."""

    def capture_frames(self, captured_at: datetime) -> tuple[ScreenshotFrame, ...]:
        """Capture each monitor and return its RGB frame in memory."""


class MssScreenshotBackend:
    """Capture monitors with one reusable, serialized MSS instance."""

    def __init__(self) -> None:
        self._screen = None
        self._screen_lock = threading.RLock()

    def _get_screen(self):
        if self._screen is None:
            try:
                import mss
            except ImportError as exc:
                raise ScreenshotBackendUnavailable(
                    "Screenshot capture requires mss. Install it with: "
                    "python -m pip install -r requirements.txt"
                ) from exc
            self._screen = mss.mss()
        return self._screen

    def capture_frames(self, captured_at: datetime) -> tuple[ScreenshotFrame, ...]:
        try:
            with self._screen_lock:
                screen = self._get_screen()
                # MSS index 0 is the combined virtual desktop; indices 1..N
                # are individual displays. Capture individually for processing.
                monitors = screen.monitors[1:]
                if not monitors:
                    raise ScreenshotCaptureError("No monitors are available to capture.")

                frames: list[ScreenshotFrame] = []
                for monitor_id, monitor in enumerate(monitors, start=1):
                    shot = screen.grab(monitor)
                    width = int(monitor["width"])
                    height = int(monitor["height"])
                    # MSS's .rgb property is RGB ordered (unlike its BGRA .raw
                    # buffer). Round-trip through Pillow to verify dimensions
                    # and ensure consumers receive tightly packed RGB bytes.
                    rgb_data = bytes(shot.rgb)
                    if len(rgb_data) != width * height * 3:
                        raise ScreenshotCaptureError(
                            f"Monitor {monitor_id} returned an invalid RGB buffer."
                        )
                    with Image.frombytes("RGB", (width, height), rgb_data) as rgb_image:
                        rgb_bytes = rgb_image.tobytes()
                    frames.append(
                        ScreenshotFrame(
                            monitor_id=monitor_id,
                            is_primary=monitor_id == 1,
                            left=int(monitor["left"]),
                            top=int(monitor["top"]),
                            width=width,
                            height=height,
                            captured_at=captured_at,
                            rgb=rgb_bytes,
                        )
                    )
            return tuple(frames)
        except ScreenshotCaptureError:
            raise
        except Exception as exc:
            raise ScreenshotCaptureError("The desktop screenshot could not be captured.") from exc

    def reset(self) -> None:
        """Recreate MSS's native capture context after a failed capture."""

        with self._screen_lock:
            self.close()

    def close(self) -> None:
        """Release the reusable native capture context."""

        with self._screen_lock:
            screen = self._screen
            self._screen = None
            if screen is not None:
                screen.close()


CaptureHandler = Callable[[tuple[ScreenshotFrame, ...]], None]
ErrorHandler = Callable[[ScreenshotCaptureError], None]


class ScreenshotCaptureService:
    """Capture frames on demand or at an explicitly started interval.

    In periodic mode, frames are passed to ``on_capture`` synchronously on the
    capture worker. The callback should process them promptly and must not
    retain them; after it returns this service releases its frame references.
    If no callback is provided, periodic frames are immediately discarded.
    """

    def __init__(
        self,
        interval_seconds: float = 60.0,
        backend: ScreenshotBackend | None = None,
        on_capture: CaptureHandler | None = None,
        on_error: ErrorHandler | None = None,
        max_retries: int = 3,
        retry_delay_seconds: float = 0.2,
    ) -> None:
        if interval_seconds <= 0:
            raise ValueError("interval_seconds must be greater than zero")
        if max_retries < 0:
            raise ValueError("max_retries must be zero or greater")
        if retry_delay_seconds < 0:
            raise ValueError("retry_delay_seconds must be zero or greater")

        self.interval_seconds = float(interval_seconds)
        self.max_retries = max_retries
        self.retry_delay_seconds = retry_delay_seconds
        self._backend = backend or MssScreenshotBackend()
        self._on_capture = on_capture
        self._on_error = on_error
        self._stop_event = threading.Event()
        self._paused_event = threading.Event()
        self._thread: threading.Thread | None = None
        self._state_lock = threading.Lock()

    @property
    def is_running(self) -> bool:
        """Whether the periodic worker is active."""

        with self._state_lock:
            return self._thread is not None and self._thread.is_alive()

    @property
    def is_paused(self) -> bool:
        """Whether capture is paused."""

        return self._paused_event.is_set()

    def capture_once(self) -> tuple[ScreenshotFrame, ...]:
        """Capture, convert, validate, and retry frames before returning them."""

        if self._paused_event.is_set():
            raise ScreenshotCapturePausedError("Screenshot capture is paused.")

        last_error: ScreenshotCaptureError | None = None
        for attempt in range(self.max_retries + 1):
            if self._paused_event.is_set():
                raise ScreenshotCapturePausedError("Screenshot capture was paused during retry.")
            try:
                frames = self._backend.capture_frames(datetime.now(timezone.utc))
                self._validate_frames(frames)
                if attempt:
                    logger.info("Screenshot capture recovered after %s retry attempt(s)", attempt)
                return frames
            except ScreenshotBackendUnavailable:
                raise
            except ScreenshotCaptureError as exc:
                last_error = exc
            except Exception as exc:
                last_error = ScreenshotCaptureError("The screenshot backend failed.")
                last_error.__cause__ = exc

            if attempt < self.max_retries:
                logger.warning(
                    "Invalid screenshot capture (%s/%s): %s; retrying",
                    attempt + 1,
                    self.max_retries + 1,
                    last_error,
                )
                reset_backend = getattr(self._backend, "reset", None)
                if callable(reset_backend):
                    try:
                        reset_backend()
                    except Exception:
                        logger.exception("Could not reset screenshot capture backend")
                if self.retry_delay_seconds:
                    time.sleep(self.retry_delay_seconds)

        failure = ScreenshotCaptureError(
            f"Screenshot validation failed after {self.max_retries + 1} attempt(s): "
            f"{last_error or 'no frames returned'}"
        )
        logger.error("Screenshot capture failed: %s", failure)
        raise failure from last_error

    @staticmethod
    def _validate_frames(frames: tuple[ScreenshotFrame, ...]) -> None:
        if not frames:
            raise ScreenshotCaptureError("No monitor frames were returned.")
        monitor_ids: set[int] = set()
        for frame in frames:
            if frame.monitor_id in monitor_ids:
                raise ScreenshotCaptureError(
                    f"Duplicate frame for monitor {frame.monitor_id}."
                )
            monitor_ids.add(frame.monitor_id)
            if frame.width <= 0 or frame.height <= 0:
                raise ScreenshotCaptureError(
                    f"Monitor {frame.monitor_id} returned invalid dimensions."
                )
            expected_size = frame.width * frame.height * 3
            if len(frame.rgb) != expected_size:
                raise ScreenshotCaptureError(
                    f"Monitor {frame.monitor_id} RGB data has {len(frame.rgb)} bytes; "
                    f"expected {expected_size}."
                )

            pixels = np.frombuffer(frame.rgb, dtype=np.uint8)
            # A uniform, near-black frame is the common DWM/GDI failure mode.
            # Retry it instead of sending a false blank screen to image/OCR.
            if pixels.size and int(pixels.max()) <= 1 and int(pixels.min()) <= 1:
                raise ScreenshotCaptureError(
                    f"Monitor {frame.monitor_id} returned an all-black frame."
                )

    def start(self, *, capture_immediately: bool = True) -> None:
        """Start periodic capture in a background thread; does not save files."""

        with self._state_lock:
            if self._thread is not None and self._thread.is_alive():
                return
            self._stop_event.clear()
            self._thread = threading.Thread(
                target=self._run_periodically,
                args=(capture_immediately,),
                name="focuspaw-screenshot-capture",
                daemon=True,
            )
            self._thread.start()

    def pause(self) -> None:
        """Pause periodic captures after any current capture/callback finishes."""

        self._paused_event.set()

    def resume(self) -> None:
        """Resume periodic capture after a pause."""

        self._paused_event.clear()

    def stop(self, timeout: float | None = 5.0) -> None:
        """Stop periodic capture and wait up to ``timeout`` seconds."""

        with self._state_lock:
            thread = self._thread
            self._stop_event.set()

        if thread is not None and thread is not threading.current_thread():
            thread.join(timeout=timeout)

        with self._state_lock:
            if thread is self._thread and (thread is None or not thread.is_alive()):
                self._thread = None
                self._close_backend()

    def close(self) -> None:
        """Stop capture and release backend resources; safe to call repeatedly."""

        self.stop()
        if not self.is_running:
            self._close_backend()

    def _close_backend(self) -> None:
        close_backend = getattr(self._backend, "close", None)
        if callable(close_backend):
            try:
                close_backend()
            except Exception:
                logger.exception("Could not close screenshot capture backend")

    def _run_periodically(self, capture_immediately: bool) -> None:
        try:
            if not capture_immediately and self._wait_interval_or_control():
                return

            while not self._stop_event.is_set():
                if self._wait_while_paused():
                    break

                try:
                    frames = self.capture_once()
                    if self._on_capture is not None:
                        try:
                            self._on_capture(frames)
                        except Exception:
                            logger.exception("Screenshot processing callback failed")
                    del frames
                except ScreenshotCaptureError as exc:
                    if isinstance(exc, ScreenshotCapturePausedError):
                        continue
                    logger.warning("Screenshot capture failed: %s", exc)
                    if self._on_error is not None:
                        try:
                            self._on_error(exc)
                        except Exception:
                            logger.exception("Screenshot error handler failed")

                if self._wait_interval_or_control():
                    break
        finally:
            if self._stop_event.is_set():
                self._close_backend()

    def _wait_while_paused(self) -> bool:
        while self._paused_event.is_set() and not self._stop_event.is_set():
            self._stop_event.wait(0.1)
        return self._stop_event.is_set()

    def _wait_interval_or_control(self) -> bool:
        """Wait the configured interval, waking periodically for pause/stop."""

        remaining = self.interval_seconds
        while remaining > 0:
            if self._stop_event.is_set():
                return True
            if self._paused_event.is_set():
                return self._wait_while_paused()
            step = min(remaining, 0.1)
            self._stop_event.wait(step)
            remaining -= step
        return self._stop_event.is_set()


__all__ = [
    "MssScreenshotBackend",
    "ScreenshotBackendUnavailable",
    "ScreenshotCaptureError",
    "ScreenshotCapturePausedError",
    "ScreenshotCaptureService",
    "ScreenshotFrame",
]
