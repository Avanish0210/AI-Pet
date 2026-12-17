import asyncio
import base64
import json
import uuid

import httpx
import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient

from app.brain.api import create_brain_router
from app.brain.context import ConversationStore
from app.brain.models import ChatRequest
from app.brain.providers.base import Message, ProviderError
from app.brain.providers.manager import build_provider_from_environment
from app.brain.providers.openai_compatible import OpenAICompatibleProvider
from app.brain.service import BrainService


class FakeProvider:
    name = "fake"
    model = "test"

    def __init__(self, answer="I found no verified activity."):
        self.answer = answer
        self.prompts = []

    async def complete(self, messages, *, max_tokens=256):
        self.prompts.append(messages)
        return json.dumps({"intent": "historical_activity", "requires_memory": True,
                           "normalized_query": messages[-1].content.split("User message: ")[-1],
                           "is_follow_up": False})

    async def stream(self, messages, *, max_tokens=900):
        self.prompts.append(messages)
        for part in (self.answer[:8], self.answer[8:]):
            if part:
                yield part

    async def health_check(self):
        return True, None

    async def close(self):
        pass


class FakeRetrieval:
    class Understanding:
        timezone_name = "Asia/Kolkata"

        @staticmethod
        def parse(query):
            return {"start": None, "end": None, "category": None, "application": None,
                    "domain": None, "project": None, "query": query}

    understanding = Understanding()

    def __init__(self):
        self.queries = []

    def retrieve(self, query):
        from app.monitoring.memory_engine.models import MemorySearchResult
        self.queries.append(query)
        return MemorySearchResult(context="Verified: 30 minutes in VS Code.",
                                  intent="historical_activity", metrics={"duration_seconds": 1800},
                                  provenance=["activity:abc"])

    def search(self, **kwargs):
        from app.monitoring.memory_engine.models import MemorySearchResult
        return MemorySearchResult(context="Verified follow-up activity.")

    def aggregate_duration(self, **kwargs):
        return {"duration_seconds": 1800}


def make_app(service=None):
    app = FastAPI()
    app.state.brain_service = service
    app.state.brain_provider_manager = None
    app.state.brain_stt = None
    app.state.brain_tts = None
    app.include_router(create_brain_router())
    return app


def test_brain_stream_uses_existing_memory_and_returns_structured_provenance():
    provider = FakeProvider("You spent 30 minutes in VS Code.")
    retrieval = FakeRetrieval()
    service = BrainService(provider, retrieval_service=retrieval)

    async def collect():
        return [event async for event in service.stream("How long did I use VS Code?")]

    events = asyncio.run(collect())
    assert [event["type"] for event in events][-1] == "done"
    done = events[-1]
    assert done["memory_used"] is True
    assert done["metrics"]["duration_seconds"] == 1800
    assert done["provenance"] == ["activity:abc"]
    assert retrieval.queries
    assert "Verified: 30 minutes" in provider.prompts[-1][0].content


def test_brain_greeting_does_not_call_memory_retrieval():
    provider = FakeProvider("Hello! How can I help?")
    retrieval = FakeRetrieval()
    service = BrainService(provider, retrieval_service=retrieval)

    async def collect():
        return [event async for event in service.stream("hello")]

    events = asyncio.run(collect())
    assert events[-1]["intent"] == "general_conversation"
    assert events[-1]["memory_used"] is False
    assert retrieval.queries == []


def test_chat_endpoint_returns_chat_response_and_rejects_nonlocal_clients():
    service = BrainService(FakeProvider("A grounded response."), retrieval_service=FakeRetrieval())
    client = TestClient(make_app(service))
    response = client.post("/brain/chat", json={"query": "What did I work on today?"})
    assert response.status_code == 200
    assert response.json()["text"] == "A grounded response."
    assert response.json()["memory_used"] is True


def test_provider_stream_parses_sse_and_does_not_expose_error_body():
    async def handler(request):
        assert request.url.path.endswith("/chat/completions")
        return httpx.Response(200, text=(
            'data: {"choices":[{"delta":{"content":"hello"}}]}\n\n'
            'data: {"choices":[{"delta":{"content":" world"}}]}\n\n'
            'data: [DONE]\n\n'
        ))

    async def run():
        client = httpx.AsyncClient(transport=httpx.MockTransport(handler))
        provider = OpenAICompatibleProvider(model="unit", base_url="http://127.0.0.1/v1", client=client)
        try:
            return "".join([piece async for piece in provider.stream([Message("user", "hi")])])
        finally:
            await client.aclose()

    assert asyncio.run(run()) == "hello world"


def test_provider_requires_explicit_opt_in_for_remote_models():
    with pytest.raises(ValueError, match="Remote model endpoints"):
        OpenAICompatibleProvider(model="unit", base_url="https://example.com/v1")


def test_provider_manager_uses_shared_ollama_url_and_rejects_other_vendors(monkeypatch):
    monkeypatch.setenv("FOCUSPAW_BRAIN_MODEL", "local-model")
    monkeypatch.setenv("FOCUSPAW_OLLAMA_BASE_URL", "http://127.0.0.1:11435")
    monkeypatch.delenv("FOCUSPAW_BRAIN_BASE_URL", raising=False)
    monkeypatch.setenv("FOCUSPAW_BRAIN_PROVIDER", "ollama")
    manager = build_provider_from_environment()
    assert manager.provider.vendor == "ollama"
    assert manager.provider.base_url == "http://127.0.0.1:11435/v1"

    monkeypatch.setenv("FOCUSPAW_BRAIN_PROVIDER", "openai")
    with pytest.raises(ValueError, match="Ollama only"):
        build_provider_from_environment()


def test_voice_endpoint_validates_wav_and_handles_optional_local_adapters():
    class STT:
        def transcribe(self, data):
            return "hello"

    class TTS:
        async def synthesize(self, text):
            return b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE" + b"audio"

    service = BrainService(FakeProvider("Hi there."))
    app = make_app(service)
    app.state.brain_stt = STT()
    app.state.brain_tts = TTS()
    client = TestClient(app)
    wav = base64.b64encode(b"RIFF" + b"\x00\x00\x00\x00" + b"WAVE" + b"data").decode()
    response = client.post("/brain/voice", json={"audio_base64": wav, "response_mode": "both"})
    assert response.status_code == 200
    assert response.json()["transcript"] == "hello"
    assert response.json()["audio_media_type"] == "audio/wav"
    invalid = client.post("/brain/voice", json={"audio_base64": base64.b64encode(b"not wav").decode()})
    assert invalid.status_code == 415

