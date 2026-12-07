from __future__ import annotations

import threading
import sys
import time
from datetime import datetime, timezone
from types import SimpleNamespace

import pytest

from app.monitoring.screenshot_capture import (
    ScreenshotCaptureError,
    ScreenshotCapturePausedError,
    ScreenshotCaptureService,
    ScreenshotFrame,
)


def make_frame(monitor_id: int, captured_at: datetime) -> ScreenshotFrame:
    return ScreenshotFrame(
        monitor_id=monitor_id,
        is_primary=monitor_id == 1,
        left=(monitor_id - 1) * 100,
        top=0,
        width=2,
        height=2,
        captured_at=captured_at,
        rgb=bytes([20, 40, 60] * 4),
    )


class FakeBackend:
    def __init__(self, *, fail_first: bool = False, monitor_count: int = 2) -> None:
        self.fail_first = fail_first
        self.monitor_count = monitor_count
        self.calls = 0

    def capture_frames(self, captured_at: datetime) -> tuple[ScreenshotFrame, ...]:
        self.calls += 1
        if self.fail_first and self.calls == 1:
            raise RuntimeError("capture unavailable")
        return tuple(make_frame(i, captured_at) for i in range(1, self.monitor_count + 1))


def test_capture_once_returns_primary_and_secondary_frames_in_memory() -> None:
    backend = FakeBackend(monitor_count=2)
    service = ScreenshotCaptureService(backend=backend)

    frames = service.capture_once()

    assert len(frames) == 2
    assert frames[0].is_primary
    assert not frames[1].is_primary
    assert all(frame.rgb == bytes([20, 40, 60] * 4) for frame in frames)
    assert all(frame.captured_at.tzinfo == timezone.utc for frame in frames)


def test_capture_error_is_normalized() -> None:
    class FailedBackend:
        def capture_frames(self, _captured_at: datetime) -> tuple[ScreenshotFrame, ...]:
            raise OSError("desktop unavailable")

    service = ScreenshotCaptureService(backend=FailedBackend())
    with pytest.raises(ScreenshotCaptureError, match="backend failed"):
        service.capture_once()


def test_periodic_capture_reports_error_and_continues_with_callback() -> None:
    backend = FakeBackend(fail_first=True, monitor_count=1)
    errors: list[ScreenshotCaptureError] = []
    captured = threading.Event()
    service = ScreenshotCaptureService(
        interval_seconds=0.02,
        backend=backend,
        on_error=errors.append,
        on_capture=lambda frames: captured.set() if frames else None,
    )

    service.start()
    try:
        assert captured.wait(timeout=2)
        assert not errors  # transient capture error recovered within retry budget
        assert backend.calls >= 2
    finally:
        service.stop()

    assert not service.is_running


def test_pause_and_resume_control_periodic_capture() -> None:
    backend = FakeBackend(monitor_count=1)
    first_capture = threading.Event()
    service = ScreenshotCaptureService(
        interval_seconds=0.02,
        backend=backend,
        on_capture=lambda _frames: first_capture.set(),
    )
    service.start()
    try:
        assert first_capture.wait(timeout=2)
        service.pause()
        assert service.is_paused
        paused_count = backend.calls
        time.sleep(0.08)
        assert backend.calls == paused_count

        first_capture.clear()
        service.resume()
        assert first_capture.wait(timeout=2)
        assert backend.calls > paused_count
    finally:
        service.stop()


def test_one_shot_capture_rejected_while_paused() -> None:
    service = ScreenshotCaptureService(backend=FakeBackend())
    service.pause()

    with pytest.raises(ScreenshotCapturePausedError):
        service.capture_once()


def test_non_positive_interval_is_rejected() -> None:
    with pytest.raises(ValueError, match="greater than zero"):
        ScreenshotCaptureService(interval_seconds=0)


class SequenceBackend:
    def __init__(self, frames: list[tuple[ScreenshotFrame, ...]]) -> None:
        self.frames = frames
        self.calls = 0
        self.resets = 0

    def capture_frames(self, captured_at: datetime) -> tuple[ScreenshotFrame, ...]:
        self.calls += 1
        current = self.frames[min(self.calls - 1, len(self.frames) - 1)]
        return tuple(
            ScreenshotFrame(
                monitor_id=frame.monitor_id,
                is_primary=frame.is_primary,
                left=frame.left,
                top=frame.top,
                width=frame.width,
                height=frame.height,
                captured_at=captured_at,
                rgb=frame.rgb,
            )
            for frame in current
        )

    def reset(self) -> None:
        self.resets += 1


def black_frame() -> ScreenshotFrame:
    return ScreenshotFrame(1, True, 0, 0, 2, 2, datetime.now(timezone.utc), bytes(12))


def valid_frame() -> ScreenshotFrame:
    return make_frame(1, datetime.now(timezone.utc))


def test_black_frame_is_retried_then_valid_frame_is_returned() -> None:
    backend = SequenceBackend([(black_frame(),), (valid_frame(),)])
    service = ScreenshotCaptureService(
        backend=backend,
        max_retries=2,
        retry_delay_seconds=0,
    )

    frames = service.capture_once()

    assert len(frames) == 1
    assert frames[0].rgb != bytes(12)
    assert backend.calls == 2
    assert backend.resets == 1


def test_capture_fails_and_logs_after_retry_limit(caplog) -> None:
    backend = SequenceBackend([(black_frame(),)])
    service = ScreenshotCaptureService(
        backend=backend,
        max_retries=2,
        retry_delay_seconds=0,
    )

    with pytest.raises(ScreenshotCaptureError, match="after 3 attempt"):
        service.capture_once()

    assert backend.calls == 3
    assert backend.resets == 2
    assert "all-black frame" in caplog.text


def test_mss_backend_reuses_instance_and_converts_rgb(monkeypatch) -> None:
    create_count = 0

    class FakeShot:
        size = (2, 2)
        rgb = bytes([255, 0, 0] * 4)

    class FakeScreen:
        monitors = [
            {"left": 0, "top": 0, "width": 2, "height": 2},
            {"left": 0, "top": 0, "width": 2, "height": 2},
        ]

        def grab(self, _monitor):
            return FakeShot()

        def close(self):
            pass

    def create_screen():
        nonlocal create_count
        create_count += 1
        return FakeScreen()

    monkeypatch.setitem(sys.modules, "mss", SimpleNamespace(mss=create_screen))
    from app.monitoring.screenshot_capture import MssScreenshotBackend

    backend = MssScreenshotBackend()
    first = backend.capture_frames(datetime.now(timezone.utc))
    second = backend.capture_frames(datetime.now(timezone.utc))
    backend.close()

    assert create_count == 1
    assert first[0].rgb == bytes([255, 0, 0] * 4)
    assert second[0].rgb == first[0].rgb
