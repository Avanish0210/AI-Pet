"""Provider contract shared by streaming and non-streaming reasoning calls."""
from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass
from typing import Protocol


@dataclass(frozen=True, slots=True)
class Message:
    role: str
    content: str


class ProviderError(RuntimeError):
    """Safe-to-display provider failure; never includes request credentials."""


class LLMProvider(Protocol):
    name: str
    model: str

    async def stream(self, messages: list[Message], *, max_tokens: int = 900) -> AsyncIterator[str]: ...

    async def complete(self, messages: list[Message], *, max_tokens: int = 256) -> str: ...

    async def health_check(self) -> tuple[bool, str | None]: ...

    async def close(self) -> None: ...
