"""FastAPI composition root for the FocusPaw local observation services."""

from __future__ import annotations

import asyncio
import logging
import os
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.monitoring.application_observation.config import ApplicationObservationConfig
from app.monitoring.application_observation.observer import ApplicationObserver
from app.monitoring.activity_analyzer.analyzer import ActivityAnalyzer
from app.monitoring.memory_engine.repository import MemoryRepository
from app.monitoring.memory_engine.api import create_memory_router
from app.monitoring.memory_engine.services import (
    MemoryContextBuilder, MemoryIngestionService, MemoryRetrievalService,
    MemoryRetentionService, MemorySummarizationService,
)
from app.brain.api import create_brain_router
from app.brain.providers.manager import build_provider_from_environment
from app.brain.service import BrainService
from app.brain.voice import VoiceConfigurationError, voice_from_environment
from app.voice_engine.api import create_voice_router
from app.voice_engine.brain_connector import BrainWebSocketClient
from app.voice_engine.config import VoiceEngineConfig
from app.voice_engine.engine import VoiceEngine
from app.monitoring.browser_observation.api import create_browser_router
from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.browser_observation.observer import BrowserObserver
from app.monitoring.models.collected_observation import CollectedObservation
from app.monitoring.observation_collector import ObservationCollector
from app.monitoring.screen_observer import ScreenObserver

logger = logging.getLogger(__name__)
load_dotenv(override=False)
browser_config = BrowserObservationConfig.from_environment()
browser_observer: BrowserObserver


def _env_flag(name: str, *, default: bool) -> bool:
    value = os.environ.get(name)
    if value is None:
        return default
    return value.strip().casefold() in {"1", "true", "yes", "on"}


def _forward_to_activity_analysis(observation: CollectedObservation) -> None:
    """Forward the common envelope to an Activity Analyzer injected at startup."""

    analyzer = getattr(app.state, "activity_analyzer", None)
    if analyzer is None:
        return
    handler = getattr(analyzer, "process_observation", None)
    if callable(handler):
        handler(observation)
    elif callable(analyzer):
        analyzer(observation)
    else:
        logger.error("Configured activity_analyzer has no process_observation interface")


@asynccontextmanager
async def lifespan(_app: FastAPI):
    expiry_task = None
    application_observer = None
    screen_observer = None
    activity_analyzer = None
    memory_repository = None
    brain_provider_manager = None
    voice_engine = None
    voice_task = None
    try:
        if _app.state.activity_analyzer is None and os.environ.get("DATABASE_URL"):
            memory_ingestion = None
            try:
                memory_repository = await asyncio.to_thread(MemoryRepository.from_environment)
                memory_ingestion = MemoryIngestionService(memory_repository)
                _app.state.memory_repository = memory_repository
                _app.state.memory_ingestion = memory_ingestion
                zone = os.getenv("FOCUSPAW_TIMEZONE", "UTC")
                _app.state.memory_retrieval = MemoryRetrievalService(memory_repository, timezone_name=zone)
                _app.state.memory_context_builder = MemoryContextBuilder(_app.state.memory_retrieval)
                _app.state.memory_summarization = MemorySummarizationService(memory_repository, timezone_name=zone)
                retention_days = int(os.getenv("FOCUSPAW_MEMORY_RETENTION_DAYS", "0"))
                _app.state.memory_retention = MemoryRetentionService(memory_repository, retention_days)
                if retention_days:
                    await asyncio.to_thread(_app.state.memory_retention.prune)
            except Exception:
                logger.exception("Memory Engine could not initialize; activity analysis will continue")
                if memory_repository is not None:
                    memory_repository.close()
                    memory_repository = None
                _app.state.memory_repository = None
                _app.state.memory_ingestion = None
                _app.state.memory_retention = None
            _app.state.activity_analyzer = await asyncio.to_thread(
                ActivityAnalyzer.from_environment,
                **({"on_activity": memory_ingestion.ingest} if memory_ingestion else {}),
            )
            if memory_ingestion:
                # Reconcile activity history after a prior ingestion outage or restart.
                try:
                    history = await asyncio.to_thread(_app.state.activity_analyzer.repository.list_recent, limit=10000)
                    for activity in reversed(history):
                        try:
                            await asyncio.to_thread(memory_ingestion.ingest, activity)
                        except Exception:
                            logger.exception("Could not reconcile an activity into memory")
                except Exception:
                    logger.exception("Could not load activity history for memory reconciliation")
        if browser_config.is_configured and _app.state.activity_analyzer is None:
            raise RuntimeError(
                "DATABASE_URL is required when authenticated browser observation is enabled"
            )
        activity_analyzer = _app.state.activity_analyzer

        if _app.state.brain_service is None and os.getenv("FOCUSPAW_BRAIN_MODEL", "").strip():
            try:
                brain_provider_manager = build_provider_from_environment()
                _app.state.brain_provider_manager = brain_provider_manager
                _app.state.brain_service = BrainService(
                    brain_provider_manager.provider,
                    retrieval_service=_app.state.memory_retrieval,
                    max_tokens=int(os.getenv("FOCUSPAW_BRAIN_MAX_TOKENS", "900")),
                )
            except Exception:
                logger.exception("AI Brain could not initialize; monitoring will continue")
                if brain_provider_manager is not None:
                    await brain_provider_manager.close()
                    brain_provider_manager = None
                _app.state.brain_provider_manager = None
                _app.state.brain_service = None
        try:
            _app.state.brain_stt, _app.state.brain_tts = voice_from_environment()
        except (VoiceConfigurationError, ValueError):
            logger.exception("Local voice adapters could not initialize")
            _app.state.brain_stt = None
            _app.state.brain_tts = None
        _app.state.voice_engine_enabled = _env_flag("FOCUSPAW_VOICE_ENGINE_ENABLED", default=False)
        if _app.state.voice_engine_enabled:
            try:
                voice_config = VoiceEngineConfig.from_environment()
            except (TypeError, ValueError):
                logger.exception("Voice Engine configuration is invalid; hands-free voice remains disabled")
                voice_config = None
                _app.state.voice_engine_enabled = False
            if voice_config is not None and (
                    _app.state.brain_service is None or _app.state.brain_stt is None
                    or _app.state.brain_tts is None or not voice_config.speak_replies):
                logger.error("Hands-free voice needs the AI Brain, local STT, and local TTS; it remains disabled")
                _app.state.voice_engine_enabled = False
            elif voice_config is not None:
                voice_engine = VoiceEngine(
                    stt=_app.state.brain_stt,
                    brain=BrainWebSocketClient(
                        os.getenv("FOCUSPAW_BRAIN_WS_URL", "ws://127.0.0.1:8000/brain/ws"),
                        timeout_seconds=float(os.getenv("FOCUSPAW_BRAIN_TIMEOUT_SECONDS", "300")),
                    ),
                    tts=_app.state.brain_tts,
                    config=voice_config,
                )
                _app.state.voice_engine = voice_engine
                voice_task = asyncio.create_task(voice_engine.run_handsfree())
                _app.state.voice_engine_task = voice_task
                voice_task.add_done_callback(_voice_task_finished)
                logger.info("Hands-free Voice Engine started with local speech providers")

        application_observer = ApplicationObserver(
            config=ApplicationObservationConfig(
                enabled=(
                    _env_flag("FOCUSPAW_APPLICATION_OBSERVATION_ENABLED", default=True)
                    and activity_analyzer is not None
                )
            ),
            on_event=observation_collector.collect,
        )
        _app.state.application_observer = application_observer
        application_observer.start()

        if _env_flag("ENABLE_SCREENSHOTS", default=False):
            screen_observer = ScreenObserver.from_environment(
                on_observation=observation_collector.collect,
            )
            _app.state.screen_observer = screen_observer
            screen_observer.start()
        else:
            _app.state.screen_observer = None
            logger.info("Screenshot observation is disabled by ENABLE_SCREENSHOTS")

        if _app.state.activity_analyzer is None:
            logger.warning(
                "Activity Analyzer is unavailable; configure DATABASE_URL to analyze observations"
            )

        if browser_config.is_configured:
            async def expire_disconnected_clients() -> None:
                while True:
                    await asyncio.to_thread(browser_observer.expire_stale_connections)
                    await asyncio.sleep(5)

            expiry_task = asyncio.create_task(expire_disconnected_clients())

        yield
    finally:
        if voice_task is not None and not voice_task.done():
            voice_task.cancel()
            try:
                await voice_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Voice Engine listener stopped with an error")
        if voice_engine is not None:
            try:
                await voice_engine.close()
            except Exception:
                logger.exception("Could not stop Voice Engine")

        if expiry_task is not None:
            expiry_task.cancel()
            try:
                await expiry_task
            except asyncio.CancelledError:
                pass
            except Exception:
                logger.exception("Browser observation expiry task failed")

        shutdowns = [
            ("browser observer", browser_observer.stop),
            ("screen observer", screen_observer.close if screen_observer is not None else None),
            (
                "application observer",
                application_observer.stop if application_observer is not None else None,
            ),
            (
                "activity analyzer",
                activity_analyzer.close if activity_analyzer is not None else None,
            ),
        ]
        for name, shutdown in shutdowns:
            if shutdown is None:
                continue
            try:
                await asyncio.to_thread(shutdown)
            except Exception:
                logger.exception("Could not stop %s", name)

        _app.state.screen_observer = None
        _app.state.application_observer = None
        _app.state.activity_analyzer = None
        _app.state.memory_repository = None
        _app.state.memory_ingestion = None
        _app.state.memory_retrieval = None
        _app.state.memory_context_builder = None
        _app.state.memory_summarization = None
        _app.state.memory_retention = None
        _app.state.brain_service = None
        _app.state.brain_provider_manager = None
        _app.state.brain_stt = None
        _app.state.brain_tts = None
        _app.state.voice_engine = None
        _app.state.voice_engine_task = None
        _app.state.voice_engine_enabled = False
        if memory_repository is not None:
            try:
                await asyncio.to_thread(memory_repository.close)
            except Exception:
                logger.exception("Could not close Memory Engine repository")
        if brain_provider_manager is not None:
            try:
                await brain_provider_manager.close()
            except Exception:
                logger.exception("Could not close AI Brain provider")


app = FastAPI(lifespan=lifespan)
observation_collector = ObservationCollector(
    on_activity_analysis=_forward_to_activity_analysis,
)
app.state.observation_collector = observation_collector
app.state.activity_analyzer = None
app.state.memory_repository = None
app.state.memory_ingestion = None
app.state.memory_retrieval = None
app.state.memory_context_builder = None
app.state.memory_summarization = None
app.state.memory_retention = None
app.state.brain_service = None
app.state.brain_provider_manager = None
app.state.brain_stt = None
app.state.brain_tts = None
app.state.voice_engine_enabled = False
app.state.voice_engine = None
app.state.voice_engine_task = None
app.state.application_observer = None
app.state.screen_observer = None
browser_observer = BrowserObserver(browser_config, on_event=observation_collector.collect)
app.state.browser_observer = browser_observer
app.include_router(create_browser_router(browser_observer, browser_config))
app.include_router(create_memory_router())
app.include_router(create_brain_router())
app.include_router(create_voice_router())

allowed_origins = [
    "http://localhost:5173",
    "http://127.0.0.1:5173",
]
if browser_config.allowed_origin:
    allowed_origins.append(browser_config.allowed_origin)

app.add_middleware(
    CORSMiddleware,
    allow_origins=allowed_origins,
    allow_credentials=False,
    allow_methods=["GET", "POST", "DELETE", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)


def _voice_task_finished(task: asyncio.Task) -> None:
    if task.cancelled():
        return
    error = task.exception()
    if error is not None:
        logger.error("Hands-free Voice Engine stopped (%s)", type(error).__name__)
