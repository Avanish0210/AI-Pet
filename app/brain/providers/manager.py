"""Environment-based provider selection and lifecycle ownership."""
from __future__ import annotations

import os

from app.brain.providers.openai_compatible import OpenAICompatibleProvider


class ProviderManager:
    def __init__(self, provider: OpenAICompatibleProvider):
        self.provider = provider

    async def health_check(self):
        return await self.provider.health_check()

    async def close(self):
        await self.provider.close()


def build_provider_from_environment() -> ProviderManager:
    vendor = os.getenv("FOCUSPAW_BRAIN_PROVIDER", "ollama").strip().casefold()
    model = os.getenv("FOCUSPAW_BRAIN_MODEL", "").strip()
    if vendor != "ollama":
        raise ValueError("FocusPaw currently supports Ollama only for Brain models.")
    if not model:
        raise ValueError("Set FOCUSPAW_BRAIN_MODEL to an installed model before enabling Brain")
    base_url = os.getenv("FOCUSPAW_OLLAMA_BASE_URL", "http://127.0.0.1:11434").rstrip("/")
    if not base_url.endswith("/v1"):
        base_url += "/v1"
    provider = OpenAICompatibleProvider(
        model=model,
        base_url=base_url,
        vendor=vendor,
        # Ollama's OpenAI-compatible API expects a non-empty bearer token, but
        # does not use this placeholder as a cloud credential.
        api_key="ollama",
        timeout_seconds=float(os.getenv("FOCUSPAW_BRAIN_TIMEOUT_SECONDS", "300")),
    )
    return ProviderManager(provider)
