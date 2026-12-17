"""Sentence-level TTS pipeline that speaks while Brain text is still streaming."""
from __future__ import annotations

import asyncio
import inspect
import logging
import re
from collections.abc import Callable

from app.voice_engine.audio import AudioPlaybackQueue
from app.voice_engine.providers import TTSProvider

logger = logging.getLogger(__name__)
_SENTENCE_BOUNDARY = re.compile(r"(?<=[.!?])(?=\s|$)|\n+")


class StreamingSpeechOutput:
    """Turn streamed response fragments into sequential TTS/playback chunks."""

    def __init__(self, tts: TTSProvider, player: AudioPlaybackQueue,
                 on_speaking: Callable[[], object] | None = None):
        self.tts = tts
        self.player = player
        self.on_speaking = on_speaking
        self._buffer = ""
        self._queue: asyncio.Queue[str | None] = asyncio.Queue()
        self._worker = asyncio.create_task(self._run())
        self._error: Exception | None = None

    async def feed(self, fragment: str) -> None:
        if self._error:
            raise RuntimeError("Speech synthesis failed") from self._error
        self._buffer += fragment
        parts = _SENTENCE_BOUNDARY.split(self._buffer)
        if len(parts) > 1:
            self._buffer = parts.pop()
            for part in parts:
                text = part.strip()
                if text:
                    await self._queue.put(text)

    async def finish(self) -> None:
        tail = self._buffer.strip()
        self._buffer = ""
        if tail:
            await self._queue.put(tail)
        await self._queue.put(None)
        await self._queue.join()
        await self._worker
        if self._error:
            raise RuntimeError("Speech synthesis or playback failed") from self._error

    async def stop(self) -> None:
        if not self._worker.done():
            self._worker.cancel()
            try:
                await self._worker
            except asyncio.CancelledError:
                pass
        await self.player.stop()
        while not self._queue.empty():
            self._queue.get_nowait()
            self._queue.task_done()
        self._buffer = ""

    async def _run(self) -> None:
        while True:
            text = await self._queue.get()
            try:
                if text is None:
                    return
                result = self.tts.synthesize(text)
                audio = await result if inspect.isawaitable(result) else result
                if self.on_speaking:
                    state = self.on_speaking()
                    if inspect.isawaitable(state):
                        await state
                await self.player.enqueue_and_wait(audio)
            except asyncio.CancelledError:
                raise
            except Exception as exc:
                self._error = exc
                logger.error("Streaming speech output failed (%s)", type(exc).__name__)
                while not self._queue.empty():
                    self._queue.get_nowait()
                    self._queue.task_done()
                return
            finally:
                self._queue.task_done()


__all__ = ["StreamingSpeechOutput"]
