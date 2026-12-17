"""In-memory WAV microphone capture and serialized speaker playback."""
from __future__ import annotations

import asyncio
import io
import logging
import queue
import threading
import time
import wave
from collections.abc import AsyncIterator
from typing import Protocol

from app.voice_engine.config import VoiceEngineConfig

logger = logging.getLogger(__name__)


class AudioDeviceError(RuntimeError):
    """A configured microphone or speaker could not be used."""


class MicrophoneCapture:
    """Push-to-talk recorder. Audio is buffered in RAM and emitted as PCM WAV."""

    def __init__(self, config: VoiceEngineConfig | None = None, *, sounddevice_module=None):
        self.config = config or VoiceEngineConfig.from_environment()
        self._sd = sounddevice_module
        self._stream = None
        self._frames: list[bytes] = []
        self._lock = threading.Lock()
        self._started_at = 0.0
        self._bytes = 0

    def _sounddevice(self):
        if self._sd is None:
            try:
                import sounddevice as sd
            except ImportError as exc:
                raise AudioDeviceError("Install the sounddevice package to record microphone audio.") from exc
            self._sd = sd
        return self._sd

    def start(self) -> None:
        if self._stream is not None:
            raise RuntimeError("Microphone capture is already active")
        sd = self._sounddevice()
        self._frames = []
        self._bytes = 0
        self._started_at = time.monotonic()

        def on_audio(indata, frame_count, _time_info, status):
            if status:
                logger.warning("Microphone reported an audio status condition")
            data = bytes(indata)
            with self._lock:
                if self._bytes + len(data) <= self._max_bytes:
                    self._frames.append(data)
                    self._bytes += len(data)

        try:
            self._stream = sd.RawInputStream(
                samplerate=self.config.sample_rate,
                channels=self.config.channels,
                dtype="int16",
                device=self.config.input_device,
                callback=on_audio,
            )
            self._stream.start()
        except Exception as exc:
            self._stream = None
            raise AudioDeviceError("Could not open the configured microphone. Check the device and Windows permission.") from exc

    @property
    def _max_bytes(self) -> int:
        return self.config.sample_rate * self.config.channels * 2 * self.config.max_recording_seconds

    def stop(self) -> bytes:
        stream, self._stream = self._stream, None
        if stream is None:
            raise RuntimeError("Microphone capture is not active")
        stop_error = None
        try:
            stream.stop()
        except Exception as exc:
            stop_error = exc
        finally:
            try:
                stream.close()
            except Exception as exc:
                stop_error = stop_error or exc
        if stop_error:
            raise AudioDeviceError("Could not stop microphone capture cleanly.") from stop_error
        duration = time.monotonic() - self._started_at
        with self._lock:
            pcm = b"".join(self._frames)
            self._frames.clear()
        if duration > self.config.max_recording_seconds:
            raise ValueError("Push-to-talk recording exceeded the configured duration limit.")
        if not pcm:
            raise ValueError("No microphone audio was captured.")
        output = io.BytesIO()
        with wave.open(output, "wb") as wav:
            wav.setnchannels(self.config.channels)
            wav.setsampwidth(2)
            wav.setframerate(self.config.sample_rate)
            wav.writeframes(pcm)
        return output.getvalue()

    def close(self) -> None:
        if self._stream is not None:
            try:
                self.stop()
            except (AudioDeviceError, ValueError, RuntimeError):
                logger.info("Microphone capture stopped during close")


class ContinuousMicrophone:
    """Low-latency microphone stream yielding PCM chunks for local VAD."""

    def __init__(self, config: VoiceEngineConfig | None = None, *, sounddevice_module=None,
                 frames_per_chunk: int = 1600, queue_chunks: int = 40):
        self.config = config or VoiceEngineConfig.from_environment()
        self._sd = sounddevice_module
        self.frames_per_chunk = frames_per_chunk
        self.queue_chunks = queue_chunks
        self._stream = None
        self._loop = None
        self._chunks = None
        self._closed = False

    async def chunks(self) -> AsyncIterator[bytes]:
        if self._stream is not None:
            raise RuntimeError("Continuous microphone stream is already open")
        sd = self._sounddevice()
        loop = asyncio.get_running_loop()
        self._loop = loop
        self._chunks = asyncio.Queue(maxsize=self.queue_chunks)
        self._closed = False

        def offer(data: bytes):
            if self._closed or self._chunks is None or self._chunks.full():
                return
            try:
                self._chunks.put_nowait(data)
            except asyncio.QueueFull:
                pass

        def callback(indata, _frames, _time_info, status):
            if status:
                logger.warning("Microphone reported an audio status condition")
            try:
                loop.call_soon_threadsafe(offer, bytes(indata))
            except RuntimeError:
                pass

        try:
            self._stream = sd.RawInputStream(
                samplerate=self.config.sample_rate,
                channels=self.config.channels,
                dtype="int16",
                blocksize=self.frames_per_chunk,
                device=self.config.input_device,
                callback=callback,
            )
            self._stream.start()
            while not self._closed:
                try:
                    yield await asyncio.wait_for(self._chunks.get(), timeout=0.5)
                except asyncio.TimeoutError:
                    continue
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            raise AudioDeviceError("Could not capture the continuous local microphone stream.") from exc
        finally:
            self.close()

    def _sounddevice(self):
        if self._sd is None:
            try:
                import sounddevice as sd
            except ImportError as exc:
                raise AudioDeviceError("Install sounddevice to capture microphone audio.") from exc
            self._sd = sd
        return self._sd

    def close(self) -> None:
        self._closed = True
        stream, self._stream = self._stream, None
        if stream is not None:
            try:
                stream.stop()
            except Exception:
                logger.warning("Continuous microphone stream stop returned an error")
            finally:
                try:
                    stream.close()
                except Exception:
                    logger.warning("Continuous microphone stream close returned an error")


class AudioPlaybackBackend(Protocol):
    async def play_wav(self, audio: bytes) -> None: ...
    def stop(self) -> None: ...


class SoundDevicePlayback:
    """Play PCM WAV audio through the selected system speaker."""

    def __init__(self, config: VoiceEngineConfig | None = None, *, sounddevice_module=None):
        self.config = config or VoiceEngineConfig.from_environment()
        self._sd = sounddevice_module
        self._active = threading.Lock()

    def _sounddevice(self):
        if self._sd is None:
            try:
                import sounddevice as sd
            except ImportError as exc:
                raise AudioDeviceError("Install the sounddevice package to play speaker audio.") from exc
            self._sd = sd
        return self._sd

    async def play_wav(self, audio: bytes) -> None:
        samples, rate, channels = _decode_pcm_wav(audio)
        try:
            await asyncio.to_thread(self._play, samples, rate, channels)
        except asyncio.CancelledError:
            self.stop()
            raise
        except AudioDeviceError:
            raise
        except Exception as exc:
            raise AudioDeviceError("Could not play audio through the configured speaker.") from exc

    def _play(self, samples, rate: int, channels: int) -> None:
        sd = self._sounddevice()
        if not self._active.acquire(blocking=False):
            raise AudioDeviceError("A speaker playback is already active")
        try:
            sd.play(samples, samplerate=rate, device=self.config.output_device, blocking=True)
        finally:
            self._active.release()

    def stop(self) -> None:
        try:
            self._sounddevice().stop()
        except Exception:
            logger.debug("Speaker stop was requested while no stream was active")


class AudioPlaybackQueue:
    """Serialize WAV playback and clear queued utterances on interruption."""

    def __init__(self, backend: AudioPlaybackBackend):
        self.backend = backend
        self._queue: asyncio.Queue[tuple[bytes, asyncio.Future]] = asyncio.Queue()
        self._worker: asyncio.Task | None = None

    async def enqueue_and_wait(self, audio: bytes) -> None:
        loop = asyncio.get_running_loop()
        finished = loop.create_future()
        await self._queue.put((audio, finished))
        if self._worker is None or self._worker.done():
            self._worker = asyncio.create_task(self._run())
        await finished

    async def _run(self) -> None:
        while not self._queue.empty():
            audio, finished = await self._queue.get()
            try:
                await self.backend.play_wav(audio)
                if not finished.done():
                    finished.set_result(None)
            except asyncio.CancelledError:
                if not finished.done():
                    finished.set_result(None)
                raise
            except Exception as exc:
                if not finished.done():
                    finished.set_exception(exc)
            finally:
                self._queue.task_done()

    async def stop(self) -> None:
        self.backend.stop()
        worker, self._worker = self._worker, None
        if worker is not None and not worker.done():
            worker.cancel()
            try:
                await worker
            except asyncio.CancelledError:
                pass
        while not self._queue.empty():
            _audio, finished = self._queue.get_nowait()
            if not finished.done():
                finished.set_result(None)
            self._queue.task_done()


def _decode_pcm_wav(audio: bytes):
    try:
        import numpy as np
        with wave.open(io.BytesIO(audio), "rb") as wav:
            channels = wav.getnchannels()
            width = wav.getsampwidth()
            rate = wav.getframerate()
            frames = wav.getnframes()
            if wav.getcomptype() != "NONE" or channels not in {1, 2} or rate < 1 or frames < 1:
                raise ValueError("Unsupported WAV format")
            raw = wav.readframes(frames)
    except (wave.Error, EOFError, ValueError) as exc:
        raise AudioDeviceError("TTS returned an invalid or unsupported WAV file.") from exc
    if width == 1:
        samples = (np.frombuffer(raw, dtype=np.uint8).astype(np.float32) - 128) / 128
    elif width == 2:
        samples = np.frombuffer(raw, dtype="<i2").astype(np.float32) / 32768
    elif width == 3:
        octets = np.frombuffer(raw, dtype=np.uint8).reshape(-1, 3).astype(np.int32)
        ints = octets[:, 0] | (octets[:, 1] << 8) | (octets[:, 2] << 16)
        ints = np.where(ints & 0x800000, ints - 0x1000000, ints)
        samples = ints.astype(np.float32) / 8388608
    elif width == 4:
        samples = np.frombuffer(raw, dtype="<i4").astype(np.float32) / 2147483648
    else:
        raise AudioDeviceError("TTS returned an unsupported PCM sample width.")
    samples = samples.reshape(-1, channels)
    return samples, rate, channels


__all__ = ["AudioDeviceError", "AudioPlaybackQueue", "ContinuousMicrophone", "MicrophoneCapture", "SoundDevicePlayback"]
