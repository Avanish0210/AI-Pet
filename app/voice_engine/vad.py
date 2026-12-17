"""Lightweight on-device voice activity detection for turn-taking and barge-in."""
from __future__ import annotations

import math
import struct


class EnergyVoiceActivityDetector:
    """RMS energy VAD for signed 16-bit mono PCM microphone chunks."""

    def __init__(self, *, threshold: float = 500):
        if threshold < 0:
            raise ValueError("VAD threshold must be non-negative")
        self.threshold = threshold

    def energy(self, pcm: bytes) -> float:
        if len(pcm) < 2:
            return 0.0
        even = pcm[: len(pcm) - (len(pcm) % 2)]
        samples = struct.unpack(f"<{len(even) // 2}h", even)
        return math.sqrt(sum(value * value for value in samples) / len(samples))

    def is_speech(self, pcm: bytes) -> bool:
        return self.energy(pcm) >= self.threshold


__all__ = ["EnergyVoiceActivityDetector"]
