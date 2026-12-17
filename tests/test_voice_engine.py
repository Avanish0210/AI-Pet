import asyncio
import io
import json
import struct
import uuid
import wave

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from starlette.websockets import WebSocketDisconnect

from app.voice_engine.audio import MicrophoneCapture
from app.voice_engine.brain_connector import BrainConnectionError, BrainTurn, BrainWebSocketClient
from app.voice_engine.config import VoiceEngineConfig
from app.voice_engine.engine import VoiceEngine
from app.voice_engine.session import VoiceSessionManager, VoiceState
from app.voice_engine import api as voice_api


def wav_bytes(seconds=0.02):
    output = io.BytesIO()
    with wave.open(output, "wb") as wav:
        wav.setnchannels(1)
        wav.setsampwidth(2)
        wav.setframerate(16000)
        wav.writeframes(b"\x00\x00" * int(16000 * seconds))
    return output.getvalue()


class FakeSTT:
    def __init__(self, transcript="test the voice engine"):
        self.transcript = transcript
        self.received = []

    def transcribe(self, audio):
        self.received.append(audio)
        return self.transcript


class FakeBrain:
    def __init__(self, text="Voice response"):
        self.text = text
        self.conversation_id = None

    async def query(self, query, conversation_id, *, on_event=None):
        assert query == "test the voice engine"
        self.conversation_id = conversation_id
        if on_event:
            await on_event({"type": "delta", "text": self.text})
            await on_event({"type": "done", "intent": "general_conversation"})
        return BrainTurn(self.text, conversation_id, {"intent": "general_conversation"})


class FakeTTS:
    def __init__(self):
        self.spoken = []

    async def synthesize(self, text):
        self.spoken.append(text)
        return wav_bytes()


class FakePlayer:
    def __init__(self):
        self.played = []
        self.stopped = False

    async def enqueue_and_wait(self, audio):
        self.played.append(audio)

    async def stop(self):
        self.stopped = True


def test_voice_engine_runs_stt_brain_tts_playback_and_reuses_conversation():
    events = []
    state_changes = []
    stt, brain, tts, player = FakeSTT(), FakeBrain(), FakeTTS(), FakePlayer()
    engine = VoiceEngine(stt=stt, brain=brain, tts=tts, player=player,
        config=VoiceEngineConfig(), on_event=events.append, on_state=state_changes.append)

    async def run():
        return await engine.process_audio(wav_bytes())

    turn = asyncio.run(run())
    assert turn.transcript == "test the voice engine"
    assert turn.response == "Voice response"
    assert brain.conversation_id == turn.conversation_id
    assert tts.spoken == ["Voice response"]
    assert len(player.played) == 1
    assert [state.state for state in state_changes] == [
        VoiceState.PROCESSING_AUDIO, VoiceState.TRANSCRIBING,
        VoiceState.WAITING_FOR_BRAIN, VoiceState.RECEIVING_RESPONSE,
        VoiceState.SPEAKING, VoiceState.IDLE,
    ]
    assert any(event.get("type") == "transcript" for event in events)
    assert engine.state == VoiceState.IDLE


def test_voice_session_manager_rejects_invalid_transitions():
    manager = VoiceSessionManager()
    with pytest.raises(ValueError, match="Invalid voice state transition"):
        manager.transition(VoiceState.SPEAKING)


def test_microphone_capture_buffers_pcm_in_memory_as_wav():
    class FakeStream:
        def __init__(self, **kwargs):
            self.callback = kwargs["callback"]

        def start(self):
            self.callback(b"\x01\x00" * 256, 256, None, None)

        def stop(self):
            pass

        def close(self):
            pass

    class FakeSoundDevice:
        RawInputStream = FakeStream

    recorder = MicrophoneCapture(sounddevice_module=FakeSoundDevice())
    recorder.start()
    captured = recorder.stop()
    with wave.open(io.BytesIO(captured), "rb") as wav:
        assert wav.getframerate() == 16000
        assert wav.getnchannels() == 1
        assert wav.getnframes() == 256


def test_empty_transcription_fails_gracefully_and_session_recovers():
    engine = VoiceEngine(stt=FakeSTT(" "), brain=FakeBrain(), player=FakePlayer())

    async def run():
        with pytest.raises(ValueError, match="No speech was recognized"):
            await engine.process_audio(wav_bytes())

    asyncio.run(run())
    assert engine.state == VoiceState.IDLE


def test_interrupt_cancels_brain_request_and_clears_playback():
    class BlockingBrain:
        def __init__(self):
            self.started = asyncio.Event()

        async def query(self, *_args, **_kwargs):
            self.started.set()
            await asyncio.Future()

    async def run():
        brain, player = BlockingBrain(), FakePlayer()
        engine = VoiceEngine(stt=FakeSTT(), brain=brain, player=player)
        task = asyncio.create_task(engine.process_audio(wav_bytes()))
        await brain.started.wait()
        await engine.interrupt()
        with pytest.raises(asyncio.CancelledError):
            await task
        assert player.stopped
        assert engine.state == VoiceState.IDLE

    asyncio.run(run())


def test_brain_connector_streams_response_events_over_websocket():
    import websockets

    async def run():
        async def handler(websocket):
            request = json.loads(await websocket.recv())
            assert request["type"] == "query"
            await websocket.send(json.dumps({"type": "conversation", "conversation_id": request["conversation_id"]}))
            await websocket.send(json.dumps({"type": "delta", "text": "Hello"}))
            await websocket.send(json.dumps({"type": "done", "intent": "general_conversation"}))

        server = await websockets.serve(handler, "127.0.0.1", 0)
        port = server.sockets[0].getsockname()[1]
        seen = []
        try:
            client = BrainWebSocketClient(f"ws://127.0.0.1:{port}/brain/ws")
            turn = await client.query("hello", uuid.uuid4(), on_event=seen.append)
            assert turn.text == "Hello"
            assert turn.completion["intent"] == "general_conversation"
            assert len(seen) == 3
        finally:
            server.close()
            await server.wait_closed()

    asyncio.run(run())


def test_voice_websocket_runs_start_stop_session_without_touching_brain_interface(monkeypatch):
    class Session:
        session_id = uuid.uuid4()

    class Turn:
        session_id = Session.session_id
        conversation_id = uuid.uuid4()
        transcript = "test the voice engine"
        response = "Voice response"
        brain_completion = {"intent": "general_conversation"}

    class FakeVoiceEngine:
        def __init__(self, **kwargs):
            self.state = VoiceState.IDLE
            self.sessions = type("Sessions", (), {"current": Session()})()
            self.callback = kwargs["on_event"]

        async def start_push_to_talk(self):
            self.state = VoiceState.LISTENING
            self.callback({"type": "voice_state", "state": "listening"})

        async def stop_push_to_talk(self):
            self.state = VoiceState.IDLE
            return Turn()

        async def interrupt(self):
            self.state = VoiceState.IDLE

        async def close(self):
            pass

    monkeypatch.setattr(voice_api, "VoiceEngine", FakeVoiceEngine)
    app = FastAPI()
    app.state.voice_engine_enabled = True
    app.state.brain_stt = object()
    app.state.brain_service = object()
    app.state.brain_tts = None
    app.include_router(voice_api.create_voice_router())

    with TestClient(app) as client:
        with client.websocket_connect("/voice/ws") as websocket:
            assert websocket.receive_json()["type"] == "ready"
            websocket.send_json({"type": "start"})
            received = []
            while True:
                event = websocket.receive_json()
                received.append(event)
                if event["type"] == "recording_started":
                    break
            websocket.send_json({"type": "stop"})
            while True:
                event = websocket.receive_json()
                if event["type"] == "turn":
                    assert event["transcript"] == "test the voice engine"
                    assert event["text"] == "Voice response"
                    break


def test_voice_websocket_rejects_sessions_until_explicitly_enabled():
    app = FastAPI()
    app.state.voice_engine_enabled = False
    app.include_router(voice_api.create_voice_router())
    with TestClient(app) as client:
        with pytest.raises(WebSocketDisconnect) as disconnected:
            with client.websocket_connect("/voice/ws"):
                pass
        assert disconnected.value.code == 1013


def test_handsfree_vad_automatically_processes_utterance_and_returns_to_listening():
    speech = struct.pack("<1600h", *([4096] * 1600))
    silence = b"\x00\x00" * 1600

    class FakeContinuousMicrophone:
        async def chunks(self):
            for chunk in [silence] * 3 + [speech] * 4 + [silence] * 8:
                await asyncio.sleep(0.01)
                yield chunk
            await asyncio.sleep(0.1)

        def close(self):
            pass

    async def run():
        events = []
        engine = VoiceEngine(
            stt=FakeSTT(), brain=FakeBrain(), tts=FakeTTS(), player=FakePlayer(),
            continuous_microphone=FakeContinuousMicrophone(), on_event=events.append,
            config=VoiceEngineConfig(vad_silence_seconds=0.03, vad_minimum_speech_seconds=0.05),
        )
        await engine.run_handsfree(silence_seconds=0.03, minimum_speech_seconds=0.05)
        assert any(event.get("type") == "transcript" for event in events)
        assert any(event.get("type") == "delta" for event in events)
        assert engine.state == VoiceState.IDLE

    asyncio.run(run())


def test_sentence_tts_starts_before_brain_finishes_response():
    class StartedTTS(FakeTTS):
        def __init__(self):
            super().__init__()
            self.started = asyncio.Event()

        async def synthesize(self, text):
            self.spoken.append(text)
            self.started.set()
            return wav_bytes()

    class StreamingBrain:
        def __init__(self, tts_adapter):
            self.tts_adapter = tts_adapter

        async def query(self, _query, conversation_id, *, on_event):
            await on_event({"type": "delta", "text": "First sentence. "})
            await asyncio.wait_for(self.tts_adapter.started.wait(), timeout=1)
            await on_event({"type": "delta", "text": "Second sentence."})
            await on_event({"type": "done"})
            return BrainTurn("First sentence. Second sentence.", conversation_id, {})

    async def run():
        tts, player = StartedTTS(), FakePlayer()
        engine = VoiceEngine(stt=FakeSTT(), brain=StreamingBrain(tts), tts=tts, player=player)
        turn = await engine.process_audio(wav_bytes())
        assert turn.response == "First sentence. Second sentence."
        assert tts.spoken == ["First sentence.", "Second sentence."]
        assert len(player.played) == 2

    asyncio.run(run())


def test_handsfree_speech_barge_in_cancels_current_response_and_processes_new_turn():
    speech = struct.pack("<1600h", *([4096] * 1600))
    silence = b"\x00\x00" * 1600

    class FakeContinuousMicrophone:
        async def chunks(self):
            initial = [silence] * 3 + [speech] * 4 + [silence] * 8
            barge = [speech] * 5 + [silence] * 8
            for chunk in initial + barge:
                await asyncio.sleep(0.01)
                yield chunk
            await asyncio.sleep(0.1)

        def close(self):
            pass

    class InterruptibleBrain:
        def __init__(self):
            self.calls = 0
            self.interrupted = asyncio.Event()

        async def query(self, _query, conversation_id, *, on_event):
            self.calls += 1
            if self.calls == 1:
                try:
                    await asyncio.Future()
                except asyncio.CancelledError:
                    self.interrupted.set()
                    raise
            await on_event({"type": "delta", "text": "Second turn."})
            await on_event({"type": "done"})
            return BrainTurn("Second turn.", conversation_id, {})

    async def run():
        brain = InterruptibleBrain()
        engine = VoiceEngine(
            stt=FakeSTT(), brain=brain, tts=FakeTTS(), player=FakePlayer(),
            continuous_microphone=FakeContinuousMicrophone(),
            config=VoiceEngineConfig(vad_silence_seconds=0.03, vad_minimum_speech_seconds=0.05),
        )
        await engine.run_handsfree(silence_seconds=0.03, minimum_speech_seconds=0.05,
                                   barge_in_threshold=900, barge_in_chunks=3)
        assert brain.calls == 2
        assert brain.interrupted.is_set()
        assert engine.state == VoiceState.IDLE

    asyncio.run(run())


def test_brain_failure_is_recovered_with_a_spoken_error_prompt():
    class OfflineBrain:
        async def query(self, *_args, **_kwargs):
            raise BrainConnectionError("Could not connect to the local Brain service.")

    async def run():
        tts, player = FakeTTS(), FakePlayer()
        engine = VoiceEngine(stt=FakeSTT(), brain=OfflineBrain(), tts=tts, player=player)
        with pytest.raises(BrainConnectionError):
            await engine.process_audio(wav_bytes())
        assert tts.spoken == ["I can't reach my local AI service right now. Please try again shortly."]
        assert len(player.played) == 1
        assert engine.state == VoiceState.IDLE

    asyncio.run(run())

