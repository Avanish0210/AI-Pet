"""Replaceable speech provider interfaces for voice input and output."""
from __future__ import annotations

from collections.abc import Awaitable
from typing import Protocol


class STTProvider(Protocol):
    def transcribe(self, wav_audio: bytes) -> str: ...


class TTSProvider(Protocol):
    def synthesize(self, text: str) -> bytes | Awaitable[bytes]: ...


__all__ = ["STTProvider", "TTSProvider"]
