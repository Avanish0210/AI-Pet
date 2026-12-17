"""Loopback-only WebSocket event relay and push-to-talk fallback."""
from __future__ import annotations

import asyncio
import ipaddress
import logging
import os

from fastapi import APIRouter, Request, WebSocket, WebSocketDisconnect

from app.voice_engine.brain_connector import BrainWebSocketClient
from app.voice_engine.config import VoiceEngineConfig
from app.voice_engine.engine import VoiceEngine

logger = logging.getLogger(__name__)


def create_voice_router() -> APIRouter:
    router = APIRouter(prefix="/voice", tags=["voice"])
    microphone_lock = asyncio.Lock()

    @router.get("/status")
    async def voice_status(request: Request):
        """Expose a small local diagnostic for backend-only voice setup."""
        state = request.app.state
        engine = getattr(state, "voice_engine", None)
        task = getattr(state, "voice_engine_task", None)
        enabled = bool(getattr(state, "voice_engine_enabled", False))
        listening = bool(task is not None and not task.done())
        return {
            "enabled": enabled,
            "listening": listening,
            "mode": "handsfree" if listening else "inactive",
            "state": engine.state.value if engine is not None else None,
            "brain_ready": getattr(state, "brain_service", None) is not None,
            "stt_ready": getattr(state, "brain_stt", None) is not None,
            "tts_ready": getattr(state, "brain_tts", None) is not None,
        }

    @router.websocket("/ws")
    async def voice_session(websocket: WebSocket):
        host = websocket.client.host if websocket.client else ""
        if not _is_loopback(host):
            await websocket.close(code=1008, reason="Local Voice Engine connections only")
            return
        app_state = websocket.app.state
        if not getattr(app_state, "voice_engine_enabled", False):
            await websocket.close(code=1013, reason="Enable the local Voice Engine to start a session")
            return
        stt = getattr(app_state, "brain_stt", None)
        if stt is None or getattr(app_state, "brain_service", None) is None:
            await websocket.close(code=1013, reason="Configure local STT and the Brain first")
            return

        await websocket.accept()
        shared_engine = getattr(app_state, "voice_engine", None)
        shared_task = getattr(app_state, "voice_engine_task", None)
        if shared_engine is not None and shared_task is not None and not shared_task.done():
            await _relay_handsfree_events(websocket, shared_engine)
            return

        config = VoiceEngineConfig.from_environment()
        event_queue: asyncio.Queue[dict] = asyncio.Queue()
        send_lock = asyncio.Lock()

        async def send(event: dict):
            async with send_lock:
                await websocket.send_json(event)

        engine = VoiceEngine(
            stt=stt,
            brain=BrainWebSocketClient(
                os.getenv("FOCUSPAW_BRAIN_WS_URL", "ws://127.0.0.1:8000/brain/ws"),
                timeout_seconds=float(os.getenv("FOCUSPAW_BRAIN_TIMEOUT_SECONDS", "300")),
            ),
            tts=getattr(app_state, "brain_tts", None),
            config=config,
            on_event=event_queue.put_nowait,
        )
        session_active = False
        turn_task: asyncio.Task | None = None
        sender_task = asyncio.create_task(_send_events(websocket, event_queue, send_lock))

        async def finish_turn():
            nonlocal session_active
            try:
                turn = await engine.stop_push_to_talk()
                await send({"type": "turn", "session_id": str(turn.session_id),
                    "conversation_id": str(turn.conversation_id), "transcript": turn.transcript,
                    "text": turn.response, "completion": turn.brain_completion})
            except asyncio.CancelledError:
                await send({"type": "cancelled"})
            except Exception as exc:
                await send({"type": "error", "message": _safe_error(exc)})
            finally:
                if session_active:
                    microphone_lock.release()
                    session_active = False

        try:
            await send({"type": "ready", "push_to_talk_shortcut": config.push_to_talk_shortcut,
                        "speak_replies": config.speak_replies})
            while True:
                message = await websocket.receive_json()
                if not isinstance(message, dict):
                    await send({"type": "error", "message": "Expected a JSON object."})
                    continue
                command = message.get("type")
                if command == "start":
                    if turn_task is not None and not turn_task.done():
                        await engine.interrupt()
                        await turn_task
                    if microphone_lock.locked():
                        await send({"type": "error", "message": "Another local voice session is using the microphone."})
                        continue
                    await microphone_lock.acquire()
                    session_active = True
                    try:
                        await engine.start_push_to_talk()
                        await send({"type": "recording_started", "session_id": str(engine.sessions.current.session_id)})
                    except Exception as exc:
                        microphone_lock.release()
                        session_active = False
                        await send({"type": "error", "message": _safe_error(exc)})
                elif command == "stop":
                    if engine.state.value != "listening":
                        await send({"type": "error", "message": "No push-to-talk recording is active."})
                    elif turn_task is None or turn_task.done():
                        turn_task = asyncio.create_task(finish_turn())
                elif command in {"interrupt", "cancel"}:
                    await engine.interrupt()
                    if session_active and (turn_task is None or turn_task.done()):
                        microphone_lock.release()
                        session_active = False
                    await send({"type": "cancelled"})
                else:
                    await send({"type": "error", "message": "Expected a start, stop, interrupt, or cancel event."})
        except WebSocketDisconnect:
            pass
        finally:
            if turn_task is not None and not turn_task.done():
                turn_task.cancel()
                try:
                    await turn_task
                except asyncio.CancelledError:
                    pass
            await engine.close()
            sender_task.cancel()
            try:
                await sender_task
            except asyncio.CancelledError:
                pass
            if session_active and microphone_lock.locked():
                microphone_lock.release()

    return router


async def _relay_handsfree_events(websocket, engine: VoiceEngine) -> None:
    event_queue: asyncio.Queue[dict] = asyncio.Queue(maxsize=500)
    send_lock = asyncio.Lock()

    async def send(event: dict):
        async with send_lock:
            await websocket.send_json(event)

    def offer(event: dict):
        if not event_queue.full():
            event_queue.put_nowait(event)

    remove_listener = engine.add_event_listener(offer)
    sender_task = asyncio.create_task(_send_events(websocket, event_queue, send_lock))
    try:
        await send({"type": "ready", "mode": "handsfree", "state": engine.state.value,
                    "speak_replies": engine.config.speak_replies})
        while True:
            message = await websocket.receive_json()
            if isinstance(message, dict) and message.get("type") == "interrupt":
                await engine.interrupt()
            elif isinstance(message, dict) and message.get("type") == "stop_listening":
                await engine.stop_handsfree()
                websocket.app.state.voice_engine_enabled = False
                await send({"type": "voice_state", "state": "idle", "message": "Voice listening stopped."})
            else:
                await send({"type": "error", "message": "Hands-free listener accepts only interrupt commands."})
    except WebSocketDisconnect:
        pass
    finally:
        remove_listener()
        sender_task.cancel()
        try:
            await sender_task
        except asyncio.CancelledError:
            pass


async def _send_events(websocket, event_queue: asyncio.Queue, send_lock: asyncio.Lock):
    while True:
        event = await event_queue.get()
        try:
            async with send_lock:
                await websocket.send_json(event)
        except Exception as exc:
            logger.debug("Voice event delivery stopped (%s)", type(exc).__name__)
            return
        finally:
            event_queue.task_done()


def _is_loopback(host: str) -> bool:
    if host == "testclient":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _safe_error(error: Exception) -> str:
    if isinstance(error, (ValueError, RuntimeError)) and str(error):
        return str(error)[:240]
    return "Voice interaction could not be completed."


__all__ = ["create_voice_router"]
