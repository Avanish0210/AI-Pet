"""Loopback-only text, voice, streaming, and WebSocket Brain endpoints."""
from __future__ import annotations

import asyncio
import base64
import binascii
import ipaddress
import json
import logging

from fastapi import APIRouter, HTTPException, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import StreamingResponse
from pydantic import ValidationError

from app.brain.models import BrainHealth, ChatRequest, ChatResponse, VoiceQuery, VoiceResponse
from app.brain.providers.base import ProviderError

logger = logging.getLogger(__name__)
MAX_AUDIO_BYTES = 10 * 1024 * 1024


def create_brain_router() -> APIRouter:
    router = APIRouter(prefix="/brain", tags=["brain"])

    @router.get("/health", response_model=BrainHealth)
    async def health(request: Request) -> BrainHealth:
        _require_loopback(request)
        service = getattr(request.app.state, "brain_service", None)
        manager = getattr(request.app.state, "brain_provider_manager", None)
        if service is None or manager is None:
            return BrainHealth(ready=False, provider="", model="", detail="Configure a model to enable Brain.")
        ready, detail = await manager.health_check()
        provider = manager.provider
        return BrainHealth(ready=ready, provider=provider.name, model=provider.model, detail=detail)

    @router.post("/chat", response_model=ChatResponse)
    async def chat(request: Request, payload: ChatRequest) -> ChatResponse:
        _require_loopback(request)
        service = _brain(request)
        try:
            text, done = await _collect(service, payload.query, payload.conversation_id)
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Brain request failed")
            raise HTTPException(status_code=502, detail="The Brain could not complete this request.") from exc
        return ChatResponse(conversation_id=done["conversation_id"], text=text,
            intent=done["intent"], memory_used=done["memory_used"],
            provenance=done["provenance"], insufficient_context=done["insufficient_context"],
            date_start=done["date_start"], date_end=done["date_end"],
            timezone_name=done["timezone_name"], metrics=done["metrics"], warnings=done["warnings"])

    @router.post("/chat/stream")
    async def chat_stream(request: Request, payload: ChatRequest) -> StreamingResponse:
        _require_loopback(request)
        service = _brain(request)

        async def events():
            try:
                async for event in service.stream(payload.query, payload.conversation_id):
                    yield "data: " + json.dumps(event, ensure_ascii=False, default=str) + "\n\n"
            except asyncio.CancelledError:
                raise
            except ProviderError as exc:
                yield "data: " + json.dumps({"type": "error", "message": str(exc)}) + "\n\n"
            except Exception:
                logger.exception("Brain stream failed")
                yield "data: " + json.dumps({"type": "error", "message": "The Brain could not complete this request."}) + "\n\n"
        return StreamingResponse(events(), media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})

    @router.post("/voice", response_model=VoiceResponse)
    async def voice(request: Request, payload: VoiceQuery) -> VoiceResponse:
        _require_loopback(request)
        service = _brain(request)
        stt = getattr(request.app.state, "brain_stt", None)
        if stt is None:
            raise HTTPException(status_code=503, detail="Voice input is not configured.")
        try:
            audio = base64.b64decode(payload.audio_base64, validate=True)
        except (ValueError, binascii.Error) as exc:
            raise HTTPException(status_code=422, detail="Audio must be valid base64 WAV data.") from exc
        if len(audio) > MAX_AUDIO_BYTES:
            raise HTTPException(status_code=413, detail="Audio exceeds the 10 MB limit.")
        if not audio.startswith(b"RIFF") or audio[8:12] != b"WAVE":
            raise HTTPException(status_code=415, detail="Only WAV audio is accepted.")
        try:
            transcript = await asyncio.to_thread(stt.transcribe, audio)
            if not transcript.strip():
                raise HTTPException(status_code=422, detail="No speech was recognized.")
            text, done = await _collect(service, transcript, payload.conversation_id)
        except HTTPException:
            raise
        except ProviderError as exc:
            raise HTTPException(status_code=502, detail=str(exc)) from exc
        except Exception as exc:
            logger.exception("Voice interaction failed")
            raise HTTPException(status_code=502, detail="Voice interaction could not be completed.") from exc
        audio_output = None
        tts = getattr(request.app.state, "brain_tts", None)
        if payload.response_mode in {"voice", "both"} and tts is not None:
            try:
                generated = await tts.synthesize(text)
                audio_output = base64.b64encode(generated).decode("ascii")
            except Exception as exc:
                logger.error("Voice synthesis failed (%s)", type(exc).__name__)
                raise HTTPException(status_code=502, detail="Voice output could not be generated.") from exc
        return VoiceResponse(conversation_id=done["conversation_id"], text=text,
            intent=done["intent"], memory_used=done["memory_used"],
            provenance=done["provenance"], insufficient_context=done["insufficient_context"],
            date_start=done["date_start"], date_end=done["date_end"],
            timezone_name=done["timezone_name"], metrics=done["metrics"], warnings=done["warnings"],
            transcript=transcript, audio_base64=audio_output,
            audio_media_type="audio/wav" if audio_output else None)

    @router.websocket("/ws")
    async def websocket_chat(websocket: WebSocket):
        if not _is_loopback(websocket.client.host if websocket.client else ""):
            await websocket.close(code=1008, reason="Local Brain connections only")
            return
        service = getattr(websocket.app.state, "brain_service", None)
        if service is None:
            await websocket.close(code=1013, reason="Brain is not configured")
            return
        await websocket.accept()
        send_lock = asyncio.Lock()
        job: asyncio.Task | None = None

        async def send(event: dict) -> None:
            async with send_lock:
                await websocket.send_json(event)

        async def run_query(data: dict) -> None:
            try:
                transcript = None
                if data.get("type") == "voice":
                    voice_payload = VoiceQuery.model_validate({key: value for key, value in data.items()
                        if key in {"audio_base64", "media_type", "conversation_id", "response_mode"}})
                    try:
                        audio_data = base64.b64decode(voice_payload.audio_base64, validate=True)
                    except (ValueError, binascii.Error) as exc:
                        raise ValueError("Invalid base64 audio") from exc
                    if len(audio_data) > MAX_AUDIO_BYTES or not audio_data.startswith(b"RIFF") or audio_data[8:12] != b"WAVE":
                        raise ValueError("Audio must be a WAV smaller than 10 MB")
                    stt = getattr(websocket.app.state, "brain_stt", None)
                    if stt is None:
                        raise ValueError("Voice input is not configured")
                    transcript = await asyncio.to_thread(stt.transcribe, audio_data)
                    if not transcript.strip():
                        raise ValueError("No speech was recognized")
                    await send({"type": "transcript", "text": transcript, "final": True})
                    payload = ChatRequest(query=transcript,
                        conversation_id=voice_payload.conversation_id,
                        response_mode=voice_payload.response_mode)
                else:
                    payload = ChatRequest.model_validate({key: data[key] for key in (
                        "query", "conversation_id", "response_mode") if key in data})
                completion = None
                response_parts: list[str] = []
                async for event in service.stream(payload.query, payload.conversation_id):
                    if event["type"] == "done":
                        completion = event
                    elif event["type"] == "delta":
                        response_parts.append(event["text"])
                    await send(event)
                tts = getattr(websocket.app.state, "brain_tts", None)
                if completion and payload.response_mode in {"voice", "both"} and tts is not None:
                    audio = await tts.synthesize("".join(response_parts).strip())
                    await send({"type": "audio", "media_type": "audio/wav",
                        "audio_base64": base64.b64encode(audio).decode("ascii")})
            except asyncio.CancelledError:
                raise
            except (ValidationError, ValueError, TypeError) as exc:
                await send({"type": "error", "message": "Invalid query message."})
            except ProviderError as exc:
                await send({"type": "error", "message": str(exc)})
            except Exception:
                logger.exception("Brain WebSocket query failed")
                await send({"type": "error", "message": "The Brain could not complete this request."})

        try:
            while True:
                message = await websocket.receive_json()
                if not isinstance(message, dict):
                    await send({"type": "error", "message": "Messages must be JSON objects."})
                    continue
                kind = message.get("type")
                if kind == "cancel":
                    if job is not None and not job.done():
                        job.cancel()
                        try:
                            await job
                        except asyncio.CancelledError:
                            pass
                        await send({"type": "cancelled"})
                    continue
                if kind not in {"query", "voice"}:
                    await send({"type": "error", "message": "Expected a query, voice, or cancel event."})
                    continue
                if job is not None and not job.done():
                    job.cancel()
                    try:
                        await job
                    except asyncio.CancelledError:
                        pass
                    await send({"type": "cancelled", "reason": "superseded"})
                job = asyncio.create_task(run_query(message))
        except WebSocketDisconnect:
            pass
        finally:
            if job is not None and not job.done():
                job.cancel()
                try:
                    await job
                except asyncio.CancelledError:
                    pass
    return router


async def _collect(service, query, conversation_id):
    pieces: list[str] = []
    done = None
    async for event in service.stream(query, conversation_id):
        if event["type"] == "delta":
            pieces.append(event["text"])
        elif event["type"] == "done":
            done = event
    if done is None:
        raise ProviderError("The Brain ended without a response.")
    return "".join(pieces).strip(), done


def _brain(request: Request):
    service = getattr(request.app.state, "brain_service", None)
    if service is None:
        raise HTTPException(status_code=503, detail="Brain is unavailable; configure FOCUSPAW_BRAIN_MODEL.")
    return service


def _is_loopback(host: str) -> bool:
    if host == "testclient":
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return host == "localhost"


def _require_loopback(request: Request) -> None:
    if not _is_loopback(request.client.host if request.client else ""):
        raise HTTPException(status_code=403, detail="Brain API is available to local clients only.")


__all__ = ["create_brain_router"]
