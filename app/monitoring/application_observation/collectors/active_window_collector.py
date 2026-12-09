"""Collect metadata for the active Windows foreground window."""

from __future__ import annotations

import logging
from datetime import datetime, timezone
from typing import Protocol

import psutil

from app.monitoring.application_observation.models.application_info import ApplicationInfo

logger = logging.getLogger(__name__)


class ActiveApplicationCollector(Protocol):
    def get_active_application(self) -> ApplicationInfo | None:
        """Return foreground app metadata, or None if no usable window exists."""


class ActiveWindowCollector:
    """Use pywin32 for the foreground HWND and psutil for process metadata."""

    def __init__(self, *, clock=lambda: datetime.now(timezone.utc)) -> None:
        self._clock = clock

    def get_active_application(self) -> ApplicationInfo | None:
        try:
            import win32gui
            import win32process
        except ImportError as exc:
            raise RuntimeError(
                "ActiveWindowCollector requires Windows and pywin32."
            ) from exc

        try:
            handle = int(win32gui.GetForegroundWindow() or 0)
            if not handle:
                return None
            _, pid = win32process.GetWindowThreadProcessId(handle)
            if not pid:
                return None
            try:
                title = win32gui.GetWindowText(handle) or ""
            except Exception:
                logger.debug("Could not read title for foreground window %s", handle, exc_info=True)
                title = ""
        except Exception:
            logger.debug("Could not identify the foreground window", exc_info=True)
            return None

        try:
            process = psutil.Process(int(pid))
            if not process.is_running():
                return None
        except (psutil.NoSuchProcess, psutil.ZombieProcess):
            logger.debug("Foreground process %s terminated during collection", pid)
            return None
        except psutil.AccessDenied:
            process = None

        process_name = None
        executable_path = None
        if process is not None:
            try:
                process_name = process.name() or None
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                return None
            except psutil.AccessDenied:
                logger.debug("Process name is inaccessible for PID %s", pid)
            try:
                executable_path = process.exe() or None
            except (psutil.NoSuchProcess, psutil.ZombieProcess):
                return None
            except psutil.AccessDenied:
                logger.debug("Executable path is inaccessible for PID %s", pid)

        name = (process_name or "").strip()
        if not name and executable_path:
            name = executable_path.replace("/", "\\").rsplit("\\", 1)[-1]
        if not name:
            name = f"Unknown application (PID {pid})"

        return ApplicationInfo(
            name=name,
            process_name=process_name,
            pid=int(pid),
            executable_path=executable_path,
            window_title=title,
            window_handle=handle,
            observed_at=self._clock(),
        )


__all__ = ["ActiveApplicationCollector", "ActiveWindowCollector"]
