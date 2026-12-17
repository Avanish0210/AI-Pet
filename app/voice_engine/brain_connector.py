"""WebSocket adapter that reuses the AI Brain's existing streaming endpoint."""
from __future__ import annotations

import asyncio
import ipaddress
import inspect
import json
import logging
import uuid
from collections.abc import Callable
from dataclasses import dataclass
from urllib.parse import urlparse

logger = logging.getLogger(__name__)


class BrainConnectionError(RuntimeError):
    """Safe user-facing Brain connection or generation failure."""


@dataclass(frozen=True, slots=True)
class BrainTurn:
    text: str
    conversation_id: uuid.UUID
    completion: dict


class BrainWebSocketClient:
    """Send transcribed text to FocusPaw and consume its existing WS events."""

    def __init__(self, uri: str = "ws://127.0.0.1:8000/brain/ws", *, timeout_seconds: float = 300):
        parsed = urlparse(uri)
        try:
            local = parsed.hostname == "localhost" or bool(parsed.hostname and ipaddress.ip_address(parsed.hostname).is_loopback)
        except ValueError:
            local = False
        if parsed.scheme != "ws" or not parsed.port or not local:
            raise ValueError("Voice Engine may connect only to the local Brain WebSocket")
        if timeout_seconds <= 0:
            raise ValueError("timeout_seconds must be positive")
        self.uri = uri
        self.timeout_seconds = timeout_seconds

    async def query(
        self,
        query: str,
        conversation_id: uuid.UUID,
        *,
        on_event: Callable[[dict], object] | None = None,
    ) -> BrainTurn:
        if not query.strip():
            raise ValueError("Transcribed query is empty")
        try:
            from websockets.asyncio.client import connect
        except ImportError as exc:
            raise BrainConnectionError("Install the websockets package to connect Voice Engine to the Brain.") from exc
        text_parts: list[str] = []
        completion = None
        try:
            async with asyncio.timeout(self.timeout_seconds):
                async with connect(self.uri, open_timeout=10, close_timeout=1, max_size=20 * 1024 * 1024) as websocket:
                    await websocket.send(json.dumps({
                        "type": "query", "query": query,
                        "conversation_id": str(conversation_id), "response_mode": "text",
                    }))
                    async for message in websocket:
                        try:
                            event = json.loads(message)
                        except (TypeError, json.JSONDecodeError) as exc:
                            raise BrainConnectionError("Brain returned an invalid event.") from exc
                        if not isinstance(event, dict):
                            raise BrainConnectionError("Brain returned an invalid event.")
                        if event.get("type") == "delta" and isinstance(event.get("text"), str):
                            text_parts.append(event["text"])
                        elif event.get("type") == "done":
                            completion = event
                        elif event.get("type") == "error":
                            raise BrainConnectionError(str(event.get("message") or "Brain request failed."))
                        if on_event:
                            result = on_event(event)
                            if inspect.isawaitable(result):
                                await result
                        if completion is not None:
                            return BrainTurn("".join(text_parts).strip(), conversation_id, completion)
        except asyncio.CancelledError:
            raise
        except BrainConnectionError:
            raise
        except TimeoutError as exc:
            raise BrainConnectionError("The Brain request timed out.") from exc
        except Exception as exc:
            logger.info("Brain WebSocket request failed (%s)", type(exc).__name__)
            raise BrainConnectionError("Could not connect to the local Brain service.") from exc
        raise BrainConnectionError("Brain disconnected before completing the response.")


__all__ = ["BrainConnectionError", "BrainTurn", "BrainWebSocketClient"]
