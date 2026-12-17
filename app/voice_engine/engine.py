"""Push-to-talk orchestration independent from the AI Brain implementation."""
from __future__ import annotations

import asyncio
import inspect
import logging
import time
import uuid
from collections import deque
from collections.abc import Callable
from dataclasses import dataclass

from app.voice_engine.audio import AudioPlaybackQueue, ContinuousMicrophone, MicrophoneCapture, SoundDevicePlayback
from app.voice_engine.brain_connector import BrainConnectionError, BrainTurn, BrainWebSocketClient
from app.voice_engine.config import VoiceEngineConfig
from app.voice_engine.session import VoiceSession, VoiceSessionManager, VoiceState
from app.voice_engine.providers import STTProvider, TTSProvider
from app.voice_engine.speech import StreamingSpeechOutput
from app.voice_engine.vad import EnergyVoiceActivityDetector

logger = logging.getLogger(__name__)


class VoiceStageError(RuntimeError):
    """A recoverable speech-input failure that can be reported verbally."""


@dataclass(frozen=True, slots=True)
class VoiceTurn:
    session_id: uuid.UUID
    conversation_id: uuid.UUID
    transcript: str
    response: str
    brain_completion: dict


class VoiceEngine:
    """Capture, transcribe, query Brain, optionally synthesize and play speech."""

    def __init__(
        self,
        *,
        stt: STTProvider,
        brain: BrainWebSocketClient,
        tts: TTSProvider | None = None,
        recorder: MicrophoneCapture | None = None,
        continuous_microphone: ContinuousMicrophone | None = None,
        player: AudioPlaybackQueue | None = None,
        vad: EnergyVoiceActivityDetector | None = None,
        config: VoiceEngineConfig | None = None,
        on_event: Callable[[dict], object] | None = None,
        on_state: Callable[[VoiceSession], None] | None = None,
    ):
        self.config = config or VoiceEngineConfig.from_environment()
        self.stt = stt
        self.brain = brain
        self.tts = tts
        self.recorder = recorder or MicrophoneCapture(self.config)
        self.continuous_microphone = continuous_microphone or ContinuousMicrophone(self.config)
        backend = SoundDevicePlayback(self.config)
        self.player = player or AudioPlaybackQueue(backend)
        self.on_event = on_event
        self._event_listeners: set[Callable[[dict], object]] = set()
        self.sessions = VoiceSessionManager(on_state=on_state)
        self.vad = vad or EnergyVoiceActivityDetector(threshold=self.config.vad_threshold)
        self._active_task: asyncio.Task | None = None
        self._active_speech: StreamingSpeechOutput | None = None
        self._continuous_task: asyncio.Task | None = None

    @property
    def state(self) -> VoiceState:
        return self.sessions.state

    @property
    def push_to_talk_shortcut(self) -> str:
        """Shortcut setting for the desktop client to bind to press/release."""
        return self.config.push_to_talk_shortcut

    def add_event_listener(self, callback: Callable[[dict], object]) -> Callable[[], None]:
        self._event_listeners.add(callback)
        return lambda: self._event_listeners.discard(callback)

    async def start_push_to_talk(self) -> None:
        if self.state != VoiceState.IDLE:
            await self.interrupt()
        self.sessions.transition(VoiceState.LISTENING)
        self._emit({"type": "voice_state", "state": VoiceState.LISTENING.value})
        try:
            self.recorder.start()
        except Exception as exc:
            await self._fail(exc)
            raise

    async def stop_push_to_talk(self) -> VoiceTurn:
        if self.state != VoiceState.LISTENING:
            raise RuntimeError("Push-to-talk is not currently recording")
        self._active_task = asyncio.current_task()
        try:
            try:
                audio = self.recorder.stop()
            except Exception as exc:
                await self._fail(exc)
                raise
            return await self.process_audio(audio, from_recording=True)
        finally:
            self._active_task = None

    async def process_audio(self, wav_audio: bytes, *, from_recording: bool = False,
                            from_handsfree: bool = False) -> VoiceTurn:
        """Process an existing in-memory WAV, useful for clients and integration tests."""
        self._active_task = asyncio.current_task()
        try:
            if from_handsfree:
                # The listener can finish a fallback utterance between the
                # capture loop's busy check and this task starting. Recover the
                # brief IDLE state instead of rejecting the captured speech.
                if self.state == VoiceState.IDLE:
                    self.sessions.transition(VoiceState.LISTENING)
                if self.state != VoiceState.LISTENING:
                    raise RuntimeError("Hands-free voice listener is not active")
                self.sessions.transition(VoiceState.PROCESSING_AUDIO)
            elif not from_recording:
                if self.state != VoiceState.IDLE:
                    raise RuntimeError("A voice session is already active")
                self.sessions.transition(VoiceState.PROCESSING_AUDIO)
            else:
                self.sessions.transition(VoiceState.PROCESSING_AUDIO)
            self._emit({"type": "voice_state", "state": VoiceState.PROCESSING_AUDIO.value})
            _validate_wav(wav_audio)

            self.sessions.transition(VoiceState.TRANSCRIBING)
            self._emit({"type": "voice_state", "state": VoiceState.TRANSCRIBING.value})
            try:
                transcript = await asyncio.to_thread(self.stt.transcribe, wav_audio)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                logger.exception("Voice transcription stage failed (%s)", type(exc).__name__)
                raise VoiceStageError("I couldn't transcribe that. Please try speaking again.") from exc
            if not isinstance(transcript, str) or not transcript.strip():
                raise ValueError("No speech was recognized")
            transcript = transcript.strip()
            self._emit({"type": "transcript", "text": transcript, "final": True})

            self.sessions.transition(VoiceState.WAITING_FOR_BRAIN)
            self._emit({"type": "voice_state", "state": VoiceState.WAITING_FOR_BRAIN.value})
            self.sessions.transition(VoiceState.RECEIVING_RESPONSE)
            self._emit({"type": "voice_state", "state": VoiceState.RECEIVING_RESPONSE.value})
            session = self.sessions.current
            speech = None
            if self.config.speak_replies and self.tts is not None:
                self._configure_tts()
                speech = StreamingSpeechOutput(self.tts, self.player, on_speaking=self._mark_speaking)
                self._active_speech = speech

            async def brain_event(event: dict):
                self._emit(event)
                if speech is not None and event.get("type") == "delta":
                    await speech.feed(event.get("text", ""))

            brain_turn: BrainTurn = await self.brain.query(
                transcript, session.conversation_id, on_event=brain_event,
            )
            if speech is not None:
                await speech.finish()
                self._active_speech = None
            self.sessions.transition(VoiceState.IDLE)
            self._emit({"type": "voice_state", "state": VoiceState.IDLE.value})
            return VoiceTurn(
                session_id=session.session_id,
                conversation_id=brain_turn.conversation_id,
                transcript=transcript,
                response=brain_turn.text,
                brain_completion=brain_turn.completion,
            )
        except asyncio.CancelledError:
            if self._active_speech is not None:
                await self._active_speech.stop()
                self._active_speech = None
            await self.player.stop()
            if self.state not in {VoiceState.INTERRUPTED, VoiceState.IDLE}:
                self.sessions.transition(VoiceState.INTERRUPTED)
                self._emit({"type": "voice_state", "state": VoiceState.INTERRUPTED.value})
            if self.state == VoiceState.INTERRUPTED:
                self.sessions.transition(VoiceState.IDLE)
            raise
        except Exception as exc:
            if self._active_speech is not None:
                await self._active_speech.stop()
                self._active_speech = None
            await self.player.stop()
            await self._fail(exc)
            raise
        finally:
            self._active_task = None

    async def run_handsfree(self, *, silence_seconds: float | None = None,
                            minimum_speech_seconds: float | None = None,
                            barge_in_threshold: float | None = None,
                            barge_in_chunks: int | None = None) -> None:
        """Listen locally, detect utterances, and interrupt playback on new speech."""
        if self.tts is None or not self.config.speak_replies:
            raise RuntimeError("Hands-free voice requires spoken replies and a configured local TTS provider")
        if self.state != VoiceState.IDLE:
            raise RuntimeError("Voice Engine is already active")
        silence_seconds = silence_seconds if silence_seconds is not None else self.config.vad_silence_seconds
        minimum_speech_seconds = minimum_speech_seconds if minimum_speech_seconds is not None else self.config.vad_minimum_speech_seconds
        barge_in_threshold = barge_in_threshold if barge_in_threshold is not None else self.config.barge_in_threshold
        barge_in_chunks = barge_in_chunks if barge_in_chunks is not None else self.config.barge_in_chunks
        self._continuous_task = asyncio.current_task()
        self.sessions.transition(VoiceState.LISTENING)
        self._emit({"type": "voice_state", "state": VoiceState.LISTENING.value, "mode": "handsfree"})
        recent: deque[bytes] = deque(maxlen=3)
        utterance: list[bytes] = []
        capturing = False
        last_voice_at = 0.0
        speech_started_at = 0.0
        barge_hits = 0
        last_level_report_at = 0.0
        frame_seconds = 1600 / self.config.sample_rate
        try:
            async for chunk in self.continuous_microphone.chunks():
                now = time.monotonic()
                task = self._active_task
                busy = task is not None and not task.done()
                energy = self.vad.energy(chunk)

                # Report level only, never audio, so backend-only users can
                # distinguish a silent/missing device from a VAD threshold issue.
                if now - last_level_report_at >= 1.0:
                    self._emit({
                        "type": "audio_level",
                        "rms": round(energy, 1),
                        "vad_threshold": self.vad.threshold,
                    })
                    last_level_report_at = now

                if busy and not capturing:
                    recent.append(chunk)
                    if energy >= barge_in_threshold:
                        barge_hits += 1
                    else:
                        barge_hits = 0
                    if barge_hits >= barge_in_chunks:
                        await self.interrupt()
                        if self.state == VoiceState.IDLE:
                            self.sessions.transition(VoiceState.LISTENING)
                            self._emit({"type": "voice_state", "state": VoiceState.LISTENING.value, "mode": "handsfree"})
                        utterance = list(recent)
                        capturing = True
                        speech_started_at = now - len(utterance) * frame_seconds
                        last_voice_at = now
                        barge_hits = 0
                    continue

                if self.state == VoiceState.IDLE and not busy:
                    self.sessions.transition(VoiceState.LISTENING)
                    self._emit({"type": "voice_state", "state": VoiceState.LISTENING.value, "mode": "handsfree"})

                if energy >= self.vad.threshold:
                    if not capturing:
                        utterance = list(recent)
                        capturing = True
                        speech_started_at = now
                        self._emit({"type": "speech_started", "rms": round(energy, 1)})
                    utterance.append(chunk)
                    last_voice_at = now
                elif capturing:
                    utterance.append(chunk)
                    elapsed = now - speech_started_at
                    if now - last_voice_at >= silence_seconds or elapsed >= self.config.max_recording_seconds:
                        if elapsed >= minimum_speech_seconds:
                            self._emit({"type": "speech_captured", "duration_seconds": round(elapsed, 2)})
                            payload = _pcm_to_wav(b"".join(utterance), self.config.sample_rate, self.config.channels)
                            self._active_task = asyncio.create_task(
                                self.process_audio(payload, from_handsfree=True)
                            )
                            self._active_task.add_done_callback(_consume_task_result)
                        utterance = []
                        capturing = False
                        recent.clear()
                        last_voice_at = speech_started_at = 0.0
                else:
                    recent.append(chunk)
        except asyncio.CancelledError:
            raise
        except Exception as exc:
            await self._fail(exc)
            raise
        finally:
            self.continuous_microphone.close()
            if self._active_task is not None and not self._active_task.done():
                self._active_task.cancel()
                try:
                    await self._active_task
                except asyncio.CancelledError:
                    pass
            await self.player.stop()
            if self.state in {VoiceState.LISTENING, VoiceState.INTERRUPTED}:
                if self.state == VoiceState.INTERRUPTED:
                    self.sessions.transition(VoiceState.IDLE)
                elif self.state == VoiceState.LISTENING:
                    self.sessions.transition(VoiceState.IDLE)
            self._continuous_task = None

    async def interrupt(self) -> None:
        """Stop recording, generation, and queued/current audio immediately."""
        task = self._active_task
        if self.state == VoiceState.LISTENING:
            self.recorder.close()
            self.sessions.transition(VoiceState.INTERRUPTED)
            self._emit({"type": "voice_state", "state": VoiceState.INTERRUPTED.value})
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        if self._active_speech is not None:
            await self._active_speech.stop()
            self._active_speech = None
        await self.player.stop()
        if self.state == VoiceState.INTERRUPTED:
            self.sessions.transition(VoiceState.IDLE)
            self._emit({"type": "voice_state", "state": VoiceState.IDLE.value})

    async def close(self) -> None:
        if self._continuous_task is not None and self._continuous_task is not asyncio.current_task():
            self._continuous_task.cancel()
            try:
                await self._continuous_task
            except asyncio.CancelledError:
                pass
        await self.interrupt()
        self.recorder.close()
        self.continuous_microphone.close()

    async def stop_handsfree(self) -> None:
        """Close the continuous microphone session on an explicit stop request."""
        task = self._continuous_task
        if task is not None and task is not asyncio.current_task() and not task.done():
            task.cancel()
            try:
                await task
            except asyncio.CancelledError:
                pass
        await self.interrupt()

    def _configure_tts(self) -> None:
        configure = getattr(self.tts, "configure", None)
        if callable(configure):
            configure(speaker_id=self.config.speech_voice, speed=self.config.speech_speed)

    def _mark_speaking(self):
        if self.state == VoiceState.RECEIVING_RESPONSE:
            self.sessions.transition(VoiceState.SPEAKING)
            self._emit({"type": "voice_state", "state": VoiceState.SPEAKING.value})

    async def _fail(self, error: Exception) -> None:
        failure_speech = None
        if isinstance(error, BrainConnectionError):
            failure_speech = "I can't reach my local AI service right now. Please try again shortly."
        elif isinstance(error, VoiceStageError):
            failure_speech = str(error)
        if self.state not in {VoiceState.ERROR, VoiceState.IDLE}:
            self.sessions.transition(VoiceState.ERROR)
            self._emit({"type": "voice_state", "state": VoiceState.ERROR.value,
                        "message": _safe_error(error)})
            if failure_speech and self.config.speak_replies and self.tts is not None:
                self.sessions.transition(VoiceState.SPEAKING)
                self._emit({"type": "voice_state", "state": VoiceState.SPEAKING.value})
                try:
                    self._configure_tts()
                    result = self.tts.synthesize(failure_speech)
                    audio = await result if inspect.isawaitable(result) else result
                    await self.player.enqueue_and_wait(audio)
                except Exception as speech_error:
                    logger.error("Could not speak the Voice Engine failure (%s)", type(speech_error).__name__)
                self.sessions.transition(VoiceState.IDLE)
                self._emit({"type": "voice_state", "state": VoiceState.IDLE.value})
            else:
                self.sessions.transition(VoiceState.IDLE)
                self._emit({"type": "voice_state", "state": VoiceState.IDLE.value})
        logger.error("Voice session failed (%s)", type(error).__name__)

    def _emit(self, event: dict):
        for callback in tuple(([self.on_event] if self.on_event else []) + list(self._event_listeners)):
            try:
                result = callback(event)
                if inspect.isawaitable(result):
                    asyncio.create_task(result)
            except Exception:
                logger.exception("Voice event callback failed")


def _validate_wav(audio: bytes) -> None:
    if not audio or len(audio) < 44 or not audio.startswith(b"RIFF") or audio[8:12] != b"WAVE":
        raise ValueError("Voice input must be a non-empty WAV audio buffer")


def _pcm_to_wav(pcm: bytes, sample_rate: int, channels: int) -> bytes:
    import io
    import wave
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(channels)
        wav.setsampwidth(2)
        wav.setframerate(sample_rate)
        wav.writeframes(pcm)
    return output.getvalue()


def _consume_task_result(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    try:
        task.exception()
    except asyncio.CancelledError:
        pass


def _safe_error(error: Exception) -> str:
    if isinstance(error, (ValueError, RuntimeError)) and str(error):
        return str(error)[:240]
    return "Voice interaction could not be completed."


__all__ = ["VoiceEngine", "VoiceTurn"]
