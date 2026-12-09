"""FastAPI composition root for the FocusPaw local observation services."""

from __future__ import annotations

import asyncio
import logging
from contextlib import asynccontextmanager

from dotenv import load_dotenv
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware

from app.monitoring.browser_observation.api import create_browser_router
from app.monitoring.browser_observation.config import BrowserObservationConfig
from app.monitoring.browser_observation.observer import BrowserObserver
from app.monitoring.models.collected_observation import CollectedObservation
from app.monitoring.observation_collector import ObservationCollector

logger = logging.getLogger(__name__)
load_dotenv(override=False)
browser_config = BrowserObservationConfig.from_environment()
browser_observer: BrowserObserver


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
    if browser_config.is_configured:
        async def expire_disconnected_clients() -> None:
            while True:
                await asyncio.to_thread(browser_observer.expire_stale_connections)
                await asyncio.sleep(5)

        expiry_task = asyncio.create_task(expire_disconnected_clients())
    try:
        yield
    finally:
        if expiry_task is not None:
            expiry_task.cancel()
            try:
                await expiry_task
            except asyncio.CancelledError:
                pass
        await asyncio.to_thread(browser_observer.stop)


app = FastAPI(lifespan=lifespan)
observation_collector = ObservationCollector(
    on_activity_analysis=_forward_to_activity_analysis,
)
app.state.observation_collector = observation_collector
app.state.activity_analyzer = None
browser_observer = BrowserObserver(browser_config, on_event=observation_collector.collect)
app.state.browser_observer = browser_observer
app.include_router(create_browser_router(browser_observer, browser_config))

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
    allow_methods=["POST", "OPTIONS"],
    allow_headers=["Authorization", "Content-Type"],
)
