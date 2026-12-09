"""Metadata for one foreground application window."""

from __future__ import annotations

import os
from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True, slots=True)
class ApplicationInfo:
    name: str
    process_name: str | None
    pid: int | None
    executable_path: str | None
    window_title: str
    window_handle: int | None
    observed_at: datetime

    def __post_init__(self) -> None:
        if not self.name.strip():
            raise ValueError("name must not be empty")
        if self.observed_at.tzinfo is None or self.observed_at.utcoffset() is None:
            raise ValueError("observed_at must be timezone-aware")

    @property
    def application_id(self) -> str:
        """Stable identity shared by windows from the same executable/app."""

        if self.executable_path:
            return os.path.normpath(self.executable_path).replace("/", "\\").casefold()
        if self.process_name:
            return self.process_name.casefold()
        return f"pid:{self.pid}" if self.pid is not None else "unknown"

    @property
    def window_id(self) -> str:
        if self.window_handle is not None:
            return f"handle:{self.window_handle}"
        return f"title:{self.window_title.casefold()}"
