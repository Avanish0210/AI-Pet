"""Backend settings for the authorized local browser extension client."""

from __future__ import annotations

import os
from dataclasses import dataclass


def _env_flag(value: str | None, default: bool) -> bool:
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


@dataclass(frozen=True, slots=True)
class BrowserObservationConfig:
    enabled: bool = True
    extension_id: str = ""
    auth_token: str = ""
    excluded_domains: tuple[str, ...] = ()
    stale_timeout_seconds: float = 90.0

    def __post_init__(self) -> None:
        if self.stale_timeout_seconds <= 0:
            raise ValueError("stale_timeout_seconds must be greater than zero")

    @property
    def is_configured(self) -> bool:
        return (
            self.enabled
            and len(self.extension_id) == 32
            and all(character in "abcdefghijklmnop" for character in self.extension_id)
            and len(self.auth_token) >= 32
        )

    @property
    def allowed_origin(self) -> str | None:
        return f"chrome-extension://{self.extension_id}" if self.is_configured else None

    @classmethod
    def from_environment(cls) -> "BrowserObservationConfig":
        excluded = os.environ.get("FOCUSPAW_BROWSER_EXCLUDED_DOMAINS", "")
        return cls(
            enabled=_env_flag(os.environ.get("FOCUSPAW_BROWSER_OBSERVATION_ENABLED"), True),
            extension_id=os.environ.get("FOCUSPAW_BROWSER_EXTENSION_ID", "").strip(),
            auth_token=os.environ.get("FOCUSPAW_BROWSER_EXTENSION_TOKEN", "").strip(),
            excluded_domains=tuple(
                value.strip() for value in excluded.replace("\n", ",").split(",") if value.strip()
            ),
            stale_timeout_seconds=float(
                os.environ.get("FOCUSPAW_BROWSER_STALE_TIMEOUT_SECONDS", "90")
            ),
        )
