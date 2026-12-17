"""Configuration for local microphone capture and speech playback."""
from __future__ import annotations

import os
from dataclasses import dataclass


@dataclass(frozen=True, slots=True)
class VoiceEngineConfig:
    sample_rate: int = 16000
    channels: int = 1
    max_recording_seconds: int = 60
    input_device: int | str | None = None
    output_device: int | str | None = None
    push_to_talk_shortcut: str = "Ctrl+Shift+Space"
    speak_replies: bool = True
    speech_speed: float = 1.0
    speech_voice: int | None = None
    vad_threshold: float = 500
    vad_silence_seconds: float = 0.7
    vad_minimum_speech_seconds: float = 0.25
    barge_in_threshold: float = 900
    barge_in_chunks: int = 3

    def __post_init__(self):
        if self.sample_rate < 8000 or self.sample_rate > 96000:
            raise ValueError("sample_rate must be between 8000 and 96000 Hz")
        if self.channels not in {1, 2}:
            raise ValueError("channels must be one or two")
        if self.max_recording_seconds < 1 or self.max_recording_seconds > 600:
            raise ValueError("max_recording_seconds must be between 1 and 600")
        if not 0.5 <= self.speech_speed <= 2.0:
            raise ValueError("speech_speed must be between 0.5 and 2.0")
        if self.speech_voice is not None and self.speech_voice < 0:
            raise ValueError("speech_voice must be a non-negative speaker ID")
        if self.vad_threshold < 0 or self.barge_in_threshold < self.vad_threshold:
            raise ValueError("barge-in threshold must be at least the non-negative VAD threshold")
        if self.vad_silence_seconds <= 0 or self.vad_minimum_speech_seconds < 0:
            raise ValueError("VAD timing settings are invalid")
        if self.barge_in_chunks < 1 or self.barge_in_chunks > 20:
            raise ValueError("barge_in_chunks must be between 1 and 20")

    @classmethod
    def from_environment(cls) -> "VoiceEngineConfig":
        return cls(
            sample_rate=int(os.getenv("FOCUSPAW_VOICE_SAMPLE_RATE", "16000")),
            channels=int(os.getenv("FOCUSPAW_VOICE_CHANNELS", "1")),
            max_recording_seconds=int(os.getenv("FOCUSPAW_VOICE_MAX_SECONDS", "60")),
            input_device=_device(os.getenv("FOCUSPAW_VOICE_INPUT_DEVICE", "")),
            output_device=_device(os.getenv("FOCUSPAW_VOICE_OUTPUT_DEVICE", "")),
            push_to_talk_shortcut=os.getenv("FOCUSPAW_VOICE_SHORTCUT", "Ctrl+Shift+Space").strip(),
            speak_replies=os.getenv("FOCUSPAW_VOICE_SPEAK_REPLIES", "true").casefold() in {"1", "true", "yes", "on"},
            speech_speed=float(os.getenv("FOCUSPAW_TTS_SPEED", "1.0")),
            speech_voice=_optional_int(os.getenv("FOCUSPAW_TTS_SPEAKER", "")),
            vad_threshold=float(os.getenv("FOCUSPAW_VOICE_VAD_THRESHOLD", "500")),
            vad_silence_seconds=float(os.getenv("FOCUSPAW_VOICE_SILENCE_SECONDS", "0.7")),
            vad_minimum_speech_seconds=float(os.getenv("FOCUSPAW_VOICE_MINIMUM_SPEECH_SECONDS", "0.25")),
            barge_in_threshold=float(os.getenv("FOCUSPAW_VOICE_BARGE_IN_THRESHOLD", "900")),
            barge_in_chunks=int(os.getenv("FOCUSPAW_VOICE_BARGE_IN_CHUNKS", "3")),
        )


def _device(value: str) -> int | str | None:
    value = value.strip()
    if not value:
        return None
    try:
        return int(value)
    except ValueError:
        return value


def _optional_int(value: str) -> int | None:
    return int(value) if value.strip() else None
