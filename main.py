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
    try:
        application_observer = ApplicationObserver(
            config=ApplicationObservationConfig(
                enabled=_env_flag("FOCUSPAW_APPLICATION_OBSERVATION_ENABLED", default=True)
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
                "Activity Analyzer is not configured; collected observations will not be analyzed"
            )

        if browser_config.is_configured:
            async def expire_disconnected_clients() -> None:
                while True:
                    await asyncio.to_thread(browser_observer.expire_stale_connections)
                    await asyncio.sleep(5)

            expiry_task = asyncio.create_task(expire_disconnected_clients())

        yield
    finally:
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


app = FastAPI(lifespan=lifespan)
observation_collector = ObservationCollector(
    on_activity_analysis=_forward_to_activity_analysis,
)
app.state.observation_collector = observation_collector
app.state.activity_analyzer = None
app.state.application_observer = None
app.state.screen_observer = None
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
