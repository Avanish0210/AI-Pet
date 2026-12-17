"""Opt-in local push-to-talk transcription and local Piper speech output."""
from __future__ import annotations

import io
import asyncio
import os
import tempfile
import threading
from pathlib import Path


class VoiceConfigurationError(RuntimeError):
    pass


class FasterWhisperSTT:
    """Local-only STT adapter; requires an already-installed model directory."""

    def __init__(self, model_path: str, *, language: str | None = None):
        self.model_path = Path(model_path).expanduser()
        if not self.model_path.is_dir():
            raise VoiceConfigurationError("Set FOCUSPAW_STT_MODEL_PATH to an installed local Whisper model directory.")
        self.language = language or os.getenv("FOCUSPAW_STT_LANGUAGE") or None
        self._model = None
        self._lock = threading.Lock()

    def _get_model(self):
        with self._lock:
            if self._model is None:
                try:
                    from faster_whisper import WhisperModel
                except ImportError as exc:
                    raise VoiceConfigurationError(
                        "Install the optional faster-whisper package to enable local speech input."
                    ) from exc
                # A path is required: this will not download a named model.
                self._model = WhisperModel(str(self.model_path), device="cpu", compute_type="int8")
            return self._model

    def transcribe(self, wav_bytes: bytes) -> str:
        try:
            from faster_whisper.audio import decode_audio
            audio = decode_audio(io.BytesIO(wav_bytes), sampling_rate=16000)
            segments, _info = self._get_model().transcribe(
                audio, language=self.language, beam_size=1, vad_filter=True,
            )
            return " ".join(segment.text.strip() for segment in segments if segment.text.strip()).strip()
        except VoiceConfigurationError:
            raise
        except Exception as exc:
            raise RuntimeError("Local speech recognition failed.") from exc


class PiperTTS:
    """Piper executable adapter that returns a temporary WAV in memory."""

    def __init__(
        self,
        *,
        executable: str = "piper",
        model_path: str,
        timeout_seconds: float = 60,
    ):
        self.executable = executable
        self.model_path = Path(model_path).expanduser()
        self.timeout_seconds = timeout_seconds
        if not self.model_path.is_file():
            raise VoiceConfigurationError("Set FOCUSPAW_TTS_MODEL_PATH to an installed local Piper voice model.")

    async def synthesize(self, text: str) -> bytes:
        if not text or len(text) > 12000:
            raise ValueError("Speech text must contain between 1 and 12000 characters.")
        handle = tempfile.NamedTemporaryFile(prefix="focuspaw-tts-", suffix=".wav", delete=False)
        output_path = Path(handle.name)
        handle.close()
        try:
            process = await asyncio.create_subprocess_exec(
                self.executable, "--model", str(self.model_path), "--output_file", str(output_path),
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.DEVNULL,
                stderr=asyncio.subprocess.PIPE,
            )
            try:
                _stdout, _stderr = await asyncio.wait_for(
                    process.communicate(text.encode("utf-8")),
                    timeout=self.timeout_seconds,
                )
            except (asyncio.TimeoutError, asyncio.CancelledError):
                process.kill()
                await process.wait()
                raise
            if process.returncode != 0 or not output_path.is_file():
                raise RuntimeError("Local speech synthesis failed. Check the Piper installation and voice model.")
            data = output_path.read_bytes()
            if not data.startswith(b"RIFF") or data[8:12] != b"WAVE":
                raise RuntimeError("Piper returned invalid WAV audio.")
            return data
        except asyncio.TimeoutError as exc:
            raise TimeoutError("Local speech synthesis timed out.") from exc
        finally:
            try:
                output_path.unlink(missing_ok=True)
            except OSError:
                pass


def voice_from_environment():
    """Create configured local adapters without downloading models."""
    stt = tts = None
    stt_mode = os.getenv("FOCUSPAW_STT_PROVIDER", "off").strip().casefold()
    if stt_mode == "faster-whisper":
        path = os.getenv("FOCUSPAW_STT_MODEL_PATH", "").strip()
        stt = FasterWhisperSTT(path)
    elif stt_mode not in {"", "off"}:
        raise VoiceConfigurationError("FOCUSPAW_STT_PROVIDER supports only off or faster-whisper.")
    tts_mode = os.getenv("FOCUSPAW_TTS_PROVIDER", "off").strip().casefold()
    if tts_mode == "piper":
        model_path = os.getenv("FOCUSPAW_TTS_MODEL_PATH", "").strip()
        tts = PiperTTS(
            executable=os.getenv("FOCUSPAW_PIPER_EXECUTABLE", "piper"),
            model_path=model_path,
            timeout_seconds=float(os.getenv("FOCUSPAW_TTS_TIMEOUT_SECONDS", "60")),
        )
    elif tts_mode not in {"", "off"}:
        raise VoiceConfigurationError("FOCUSPAW_TTS_PROVIDER supports only off or piper.")
    return stt, tts


__all__ = ["FasterWhisperSTT", "PiperTTS", "VoiceConfigurationError", "voice_from_environment"]
