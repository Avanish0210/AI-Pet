"""OpenAI-compatible streaming adapter, including local Ollama's /v1 API."""
from __future__ import annotations

import asyncio
import json
import math
from urllib.parse import urlparse

import httpx

from app.brain.providers.base import Message, ProviderError


class OpenAICompatibleProvider:
    """Async SSE provider with explicit remote opt-in and cancellable streams."""

    def __init__(
        self,
        *,
        model: str,
        base_url: str,
        vendor: str = "openai-compatible",
        api_key: str | None = None,
        allow_remote: bool = False,
        timeout_seconds: float = 300,
        client: httpx.AsyncClient | None = None,
    ) -> None:
        if not model.strip():
            raise ValueError("FOCUSPAW_BRAIN_MODEL must be configured")
        parsed = urlparse(base_url)
        if parsed.scheme not in {"http", "https"} or not parsed.netloc:
            raise ValueError("Brain provider base URL must be an absolute HTTP(S) URL")
        local = parsed.hostname in {"localhost", "127.0.0.1", "::1"}
        if not local and not allow_remote:
            raise ValueError("Remote model endpoints require FOCUSPAW_BRAIN_ALLOW_REMOTE=true")
        if timeout_seconds <= 0 or not math.isfinite(timeout_seconds):
            raise ValueError("Provider timeout must be a positive finite number")
        self.model = model.strip()
        self.vendor = vendor
        self.name = f"{vendor}:{self.model}"
        self.base_url = base_url.rstrip("/")
        self._api_key = api_key
        timeout = httpx.Timeout(connect=10, read=timeout_seconds, write=30, pool=10)
        self._client = client or httpx.AsyncClient(
            timeout=timeout,
            trust_env=not local,
            headers={"User-Agent": "FocusPaw/2"},
        )
        self._owns_client = client is None

    @property
    def _headers(self) -> dict[str, str]:
        headers = {"Accept": "text/event-stream"}
        if self._api_key:
            headers["Authorization"] = f"Bearer {self._api_key}"
        return headers

    def _payload(self, messages: list[Message], *, stream: bool, max_tokens: int) -> dict:
        payload = {
            "model": self.model,
            "messages": [{"role": message.role, "content": message.content} for message in messages],
            "stream": stream,
            "max_tokens": max_tokens,
            "temperature": 0.2,
            **({"response_format": {"type": "json_object"}} if not stream else {}),
        }
        if self.vendor == "ollama":
            payload.update({"think": False, "reasoning_effort": "none"})
        return payload

    async def stream(self, messages: list[Message], *, max_tokens: int = 900):
        url = f"{self.base_url}/chat/completions"
        try:
            async with self._client.stream(
                "POST", url, headers=self._headers,
                json=self._payload(messages, stream=True, max_tokens=max_tokens),
            ) as response:
                if response.status_code >= 400:
                    await response.aread()
                    raise ProviderError(self._status_message(response.status_code))
                pending: list[str] = []
                async for line in response.aiter_lines():
                    if not line:
                        event, pending = self._decode_event(pending)
                        if event is not None:
                            delta = self._text_delta(event)
                            if delta:
                                yield delta
                        continue
                    if line.startswith(":") or not line.startswith("data:"):
                        continue
                    data = line[5:].strip()
                    if data == "[DONE]":
                        event, pending = self._decode_event(pending)
                        if event is not None:
                            delta = self._text_delta(event)
                            if delta:
                                yield delta
                        return
                    if data:
                        pending.append(data)
                        # Most compatible servers emit one JSON object per event
                        # and may omit the blank separator.
                        if len(pending) == 1:
                            try:
                                event = json.loads(data)
                            except json.JSONDecodeError:
                                continue
                            pending.clear()
                            delta = self._text_delta(event)
                            if delta:
                                yield delta
                event, pending = self._decode_event(pending)
                if event is not None:
                    delta = self._text_delta(event)
                    if delta:
                        yield delta
        except asyncio.CancelledError:
            raise
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError("The configured AI model timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderError("Could not connect to the configured AI model.") from exc
        except (ValueError, TypeError, KeyError) as exc:
            raise ProviderError("The configured AI model returned an invalid stream.") from exc

    async def complete(self, messages: list[Message], *, max_tokens: int = 256) -> str:
        url = f"{self.base_url}/chat/completions"
        try:
            response = await self._client.post(
                url, headers=self._headers,
                json=self._payload(messages, stream=False, max_tokens=max_tokens),
            )
            if response.status_code >= 400:
                raise ProviderError(self._status_message(response.status_code))
            payload = response.json()
            content = payload["choices"][0]["message"]["content"]
            if not isinstance(content, str) or not content.strip():
                raise ProviderError("The configured AI model returned no text.")
            return content.strip()
        except asyncio.CancelledError:
            raise
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError("The configured AI model timed out.") from exc
        except httpx.HTTPError as exc:
            raise ProviderError("Could not connect to the configured AI model.") from exc
        except (ValueError, TypeError, KeyError, IndexError) as exc:
            raise ProviderError("The configured AI model returned an invalid response.") from exc

    async def health_check(self) -> tuple[bool, str | None]:
        try:
            response = await self._client.get(f"{self.base_url}/models", headers=self._headers)
            if response.status_code >= 400:
                return False, self._status_message(response.status_code)
            payload = response.json()
            models = payload.get("data", []) if isinstance(payload, dict) else []
            if isinstance(models, list) and models:
                available = {str(item.get("id", "")).casefold() for item in models if isinstance(item, dict)}
                requested = self.model.casefold()
                if requested not in available and f"{requested}:latest" not in available:
                    return False, "The model service is running, but the configured model is not listed as available."
            return True, None
        except asyncio.CancelledError:
            raise
        except (httpx.HTTPError, ValueError):
            return False, "The configured model service could not be reached."

    async def close(self) -> None:
        if self._owns_client:
            await self._client.aclose()

    @staticmethod
    def _decode_event(lines: list[str]):
        if not lines:
            return None, []
        try:
            value = json.loads("\n".join(lines))
        except json.JSONDecodeError:
            return None, []
        return (value, []) if isinstance(value, dict) else (None, [])

    @staticmethod
    def _text_delta(event: dict) -> str:
        if event.get("error"):
            # Do not return provider payloads: they can echo private headers.
            raise ProviderError("The configured AI model rejected the request.")
        choices = event.get("choices") or []
        if not choices:
            return ""
        choice = choices[0] or {}
        delta = choice.get("delta") or {}
        content = delta.get("content")
        if isinstance(content, str):
            return content
        message = choice.get("message") or {}
        content = message.get("content")
        return content if isinstance(content, str) else ""

    @staticmethod
    def _status_message(status_code: int) -> str:
        return {
            401: "The configured AI provider rejected its API key.",
            403: "The configured AI provider denied this request.",
            404: "The configured model was not found. Check its name and local model availability.",
            429: "The configured AI provider is rate limiting requests.",
        }.get(status_code, f"The configured AI provider returned HTTP {status_code}.")
