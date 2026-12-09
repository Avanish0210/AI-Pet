from __future__ import annotations

import sys
from datetime import datetime, timedelta, timezone
from types import SimpleNamespace

import psutil
import pytest

from app.monitoring.application_observation.collectors.active_window_collector import (
    ActiveWindowCollector,
)
from app.monitoring.application_observation.config import ApplicationObservationConfig
from app.monitoring.application_observation.detectors.application_switch_detector import (
    ApplicationSwitchDetector,
)
from app.monitoring.application_observation.models.application_event import (
    ApplicationSessionEvent,
    ApplicationSwitchEvent,
    WindowChangeEvent,
)
from app.monitoring.application_observation.models.application_info import ApplicationInfo
from app.monitoring.application_observation.observer import ApplicationObserver
from app.monitoring.application_observation.trackers.application_duration_tracker import (
    ApplicationDurationTracker,
)

BASE_TIME = datetime(2026, 12, 8, 10, 0, tzinfo=timezone.utc)


def app(
    name: str = "Editor",
    *,
    process_name: str = "editor.exe",
    pid: int = 101,
    path: str = r"C:\Apps\editor.exe",
    handle: int = 1,
    title: str = "Document",
    seconds: int = 0,
) -> ApplicationInfo:
    return ApplicationInfo(
        name=name,
        process_name=process_name,
        pid=pid,
        executable_path=path,
        window_title=title,
        window_handle=handle,
        observed_at=BASE_TIME + timedelta(seconds=seconds),
    )


def test_switch_detector_emits_only_on_application_identity_change() -> None:
    detector = ApplicationSwitchDetector()

    assert detector.observe(app())[0] is None
    # Distinct windows and titles for the same executable do not count as app switches.
    switch, window = detector.observe(app(handle=2, title="Other document", seconds=1))
    assert switch is None
    assert isinstance(window, WindowChangeEvent)

    switch, window = detector.observe(
        app("Browser", process_name="browser.exe", pid=202,
            path=r"C:\Apps\browser.exe", seconds=2)
    )
    assert isinstance(switch, ApplicationSwitchEvent)
    assert switch.previous_application.name == "Editor"
    assert switch.current_application.name == "Browser"
    assert window is None
    assert detector.observe(
        app("Browser", process_name="browser.exe", pid=202,
            path=r"C:\Apps\browser.exe", seconds=3)
    ) == (None, None)


def test_missing_foreground_resets_switch_baseline_without_false_switch() -> None:
    detector = ApplicationSwitchDetector()
    detector.observe(app())
    assert detector.observe(None) == (None, None)
    assert detector.observe(app("Browser", process_name="browser.exe", path="browser.exe")) == (
        None,
        None,
    )


def test_duration_tracker_uses_monotonic_time_and_tracks_multiple_sessions() -> None:
    tracker = ApplicationDurationTracker()
    tracker.observe(app(), observed_at=BASE_TIME, monotonic_at=100.0)
    ended_editor = tracker.observe(
        app("Browser", process_name="browser.exe", path="browser.exe", seconds=15),
        observed_at=BASE_TIME + timedelta(seconds=15),
        monotonic_at=115.0,
    )
    assert isinstance(ended_editor, ApplicationSessionEvent)
    assert ended_editor.duration_seconds == 15.0

    ended_browser = tracker.observe(
        None,
        observed_at=BASE_TIME + timedelta(seconds=24),
        monotonic_at=124.0,
    )
    assert ended_browser is not None
    assert ended_browser.duration_seconds == 9.0
    assert tracker.current_application is None
    assert tracker.cumulative_usage_seconds[app().application_id] == 15.0


def test_tracker_stop_finalizes_session_and_repeated_stop_is_safe() -> None:
    tracker = ApplicationDurationTracker()
    tracker.observe(app(), observed_at=BASE_TIME, monotonic_at=10.0)

    ended = tracker.stop(ended_at=BASE_TIME + timedelta(seconds=7), monotonic_at=17.5)
    assert ended is not None
    assert ended.duration_seconds == 7.5
    assert ended.session_start == BASE_TIME
    assert ended.session_end == BASE_TIME + timedelta(seconds=7)
    assert tracker.stop(monotonic_at=20.0) is None


def test_cumulative_usage_includes_the_current_open_session() -> None:
    tracker = ApplicationDurationTracker(monotonic_clock=lambda: 105.0)
    tracker.observe(app(), observed_at=BASE_TIME, monotonic_at=100.0)

    assert tracker.cumulative_usage_seconds[app().application_id] == 5.0
    tracker.stop(ended_at=BASE_TIME + timedelta(seconds=10), monotonic_at=110.0)
    assert tracker.cumulative_usage_seconds[app().application_id] == 10.0


def test_collector_reads_active_window_process_metadata(monkeypatch) -> None:
    class Process:
        def __init__(self, pid):
            assert pid == 455

        def is_running(self):
            return True

        def name(self):
            return "Editor.exe"

        def exe(self):
            return r"C:\Apps\Editor.exe"

    monkeypatch.setattr(
        "app.monitoring.application_observation.collectors.active_window_collector.psutil.Process",
        Process,
    )
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        GetForegroundWindow=lambda: 9001,
        GetWindowText=lambda handle: "notes.txt - Editor",
    ))
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(
        GetWindowThreadProcessId=lambda handle: (33, 455),
    ))

    result = ActiveWindowCollector(clock=lambda: BASE_TIME).get_active_application()

    assert result is not None
    assert result.name == "Editor.exe"
    assert result.process_name == "Editor.exe"
    assert result.pid == 455
    assert result.executable_path == r"C:\Apps\Editor.exe"
    assert result.window_title == "notes.txt - Editor"
    assert result.window_handle == 9001


def test_collector_handles_no_window_terminated_process_and_access_denied(monkeypatch) -> None:
    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        GetForegroundWindow=lambda: 0,
        GetWindowText=lambda handle: "",
    ))
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(
        GetWindowThreadProcessId=lambda handle: (0, 0),
    ))
    assert ActiveWindowCollector().get_active_application() is None

    monkeypatch.setitem(sys.modules, "win32gui", SimpleNamespace(
        GetForegroundWindow=lambda: 9001,
        GetWindowText=lambda handle: "Protected window",
    ))
    monkeypatch.setitem(sys.modules, "win32process", SimpleNamespace(
        GetWindowThreadProcessId=lambda handle: (33, 456),
    ))

    class GoneProcess:
        def __init__(self, pid):
            pass

        def is_running(self):
            return False

    monkeypatch.setattr(
        "app.monitoring.application_observation.collectors.active_window_collector.psutil.Process",
        GoneProcess,
    )
    assert ActiveWindowCollector().get_active_application() is None

    class RestrictedProcess:
        def __init__(self, pid):
            pass

        def is_running(self):
            raise psutil.AccessDenied(pid=456)

    monkeypatch.setattr(
        "app.monitoring.application_observation.collectors.active_window_collector.psutil.Process",
        RestrictedProcess,
    )
    result = ActiveWindowCollector().get_active_application()
    assert result is not None
    assert result.pid == 456
    assert result.name == "Unknown application (PID 456)"
    assert result.executable_path is None


class SequenceCollector:
    def __init__(self, values):
        self.values = iter(values)

    def get_active_application(self):
        return next(self.values)


def test_observer_generates_switch_sessions_totals_and_graceful_shutdown() -> None:
    ticks = iter(float(value) for value in range(0, 100, 10))
    events = []
    observer = ApplicationObserver(
        SequenceCollector(
            [
                app(seconds=0),
                app(handle=2, seconds=1),
                app("Browser", process_name="browser.exe", pid=202,
                    path="browser.exe", seconds=2),
                None,
                app(seconds=4),
            ]
        ),
        config=ApplicationObservationConfig(poll_interval_seconds=0.05),
        on_event=events.append,
        monotonic_clock=lambda: next(ticks),
    )

    assert observer.poll_once() == ()
    assert isinstance(observer.poll_once()[0], WindowChangeEvent)
    switch_events = observer.poll_once()
    assert any(isinstance(event, ApplicationSwitchEvent) for event in switch_events)
    assert any(isinstance(event, ApplicationSessionEvent) for event in switch_events)
    assert len(observer.poll_once()) == 1  # Finalize Browser when foreground is missing.
    assert observer.poll_once() == ()  # First app after a gap only sets the baseline.
    final_session = observer.stop()

    assert isinstance(final_session, ApplicationSessionEvent)
    assert final_session.application.name == "Editor"
    assert len([event for event in events if isinstance(event, ApplicationSwitchEvent)]) == 1
    assert len([event for event in events if isinstance(event, ApplicationSessionEvent)]) == 3
    assert observer.cumulative_usage_seconds[app().application_id] == 30.0
    assert observer.current_application is None


def test_observer_disabled_modes_and_config_validation() -> None:
    observer = ApplicationObserver(
        SequenceCollector([app()]),
        config=ApplicationObservationConfig(enabled=False),
    )
    observer.start()
    assert observer.poll_once() == ()
    assert not observer.is_running
    assert observer.stop() is None

    no_tracking_events = []
    no_tracking = ApplicationObserver(
        SequenceCollector([app()]),
        config=ApplicationObservationConfig(usage_tracking_enabled=False),
        on_event=no_tracking_events.append,
    )
    assert no_tracking.poll_once() == ()
    assert no_tracking.stop() is None
    with pytest.raises(ValueError, match="poll_interval_seconds"):
        ApplicationObservationConfig(poll_interval_seconds=0)


def test_collector_failures_become_idle_gaps_instead_of_crashing() -> None:
    class FailingCollector:
        def get_active_application(self):
            raise OSError("foreground API unavailable")

    observer = ApplicationObserver(FailingCollector())
    assert observer.poll_once() == ()
    assert observer.current_application is None
