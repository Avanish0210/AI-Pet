"""Voice interaction states and validated transitions."""
from __future__ import annotations

import logging
import threading
import uuid
from dataclasses import dataclass
from enum import StrEnum
from typing import Callable

logger = logging.getLogger(__name__)


class VoiceState(StrEnum):
    IDLE = "idle"
    LISTENING = "listening"
    PROCESSING_AUDIO = "processing_audio"
    TRANSCRIBING = "transcribing"
    WAITING_FOR_BRAIN = "waiting_for_brain"
    RECEIVING_RESPONSE = "receiving_response"
    SPEAKING = "speaking"
    INTERRUPTED = "interrupted"
    ERROR = "error"


_ALLOWED = {
    VoiceState.IDLE: {VoiceState.LISTENING, VoiceState.PROCESSING_AUDIO},
    VoiceState.LISTENING: {VoiceState.PROCESSING_AUDIO, VoiceState.IDLE, VoiceState.INTERRUPTED, VoiceState.ERROR},
    VoiceState.PROCESSING_AUDIO: {VoiceState.TRANSCRIBING, VoiceState.INTERRUPTED, VoiceState.ERROR},
    VoiceState.TRANSCRIBING: {VoiceState.WAITING_FOR_BRAIN, VoiceState.INTERRUPTED, VoiceState.ERROR},
    VoiceState.WAITING_FOR_BRAIN: {VoiceState.RECEIVING_RESPONSE, VoiceState.INTERRUPTED, VoiceState.ERROR},
    VoiceState.RECEIVING_RESPONSE: {VoiceState.SPEAKING, VoiceState.IDLE, VoiceState.INTERRUPTED, VoiceState.ERROR},
    VoiceState.SPEAKING: {VoiceState.IDLE, VoiceState.INTERRUPTED, VoiceState.ERROR},
    VoiceState.INTERRUPTED: {VoiceState.IDLE},
    VoiceState.ERROR: {VoiceState.IDLE, VoiceState.SPEAKING},
}


@dataclass(frozen=True, slots=True)
class VoiceSession:
    session_id: uuid.UUID
    conversation_id: uuid.UUID
    state: VoiceState


class VoiceSessionManager:
    def __init__(self, on_state: Callable[[VoiceSession], None] | None = None):
        self.on_state = on_state
        self._lock = threading.RLock()
        self._session_id = uuid.uuid4()
        self._conversation_id = uuid.uuid4()
        self._state = VoiceState.IDLE

    @property
    def state(self) -> VoiceState:
        with self._lock:
            return self._state

    @property
    def current(self) -> VoiceSession:
        with self._lock:
            return VoiceSession(self._session_id, self._conversation_id, self._state)

    def transition(self, next_state: VoiceState) -> VoiceSession:
        with self._lock:
            if next_state not in _ALLOWED[self._state]:
                raise ValueError(f"Invalid voice state transition: {self._state.value} -> {next_state.value}")
            if next_state == VoiceState.IDLE and self._state in {VoiceState.ERROR, VoiceState.INTERRUPTED}:
                self._session_id = uuid.uuid4()
            self._state = next_state
            session = VoiceSession(self._session_id, self._conversation_id, self._state)
        if self.on_state:
            try:
                self.on_state(session)
            except Exception:
                logger.exception("Voice state callback failed")
        return session
