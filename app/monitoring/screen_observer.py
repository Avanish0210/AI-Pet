"""Wire screenshot capture through image, OCR, vision, and observation storage."""

from __future__ import annotations

import os
from typing import Callable

from app.database.repositories.screen_observation import PostgresScreenObservationRepository
from app.monitoring.image_processing import ImageProcessingService
from app.monitoring.observation_processor import ObservationProcessor, ObservationRepository
from app.monitoring.ocr_engine import OCREngine
from app.monitoring.screenshot_capture import (
    ErrorHandler,
    ScreenshotBackend,
    ScreenshotCaptureService,
)
from app.monitoring.vision_analyzer import OllamaVisionProvider, VisionProvider, VisionAnalyzer

class ScreenObserver:
    """Own the live five-stage screenshot observation pipeline.

    Screenshots remain in memory. Periodic capture feeds each monitor frame
    through image processing and OCR, optionally through a vision provider,
    then stores only the structured observation in the configured repository.
    """

    def __init__(
        self,
        repository: ObservationRepository,
        *,
        interval_seconds: float = 60.0,
        backend: ScreenshotBackend | None = None,
        vision_provider: VisionProvider | None = None,
        ocr_engine: OCREngine | None = None,
        on_observation: Callable | None = None,
        on_capture_error: ErrorHandler | None = None,
        max_retries: int = 3,
    ) -> None:
        self.observation_processor = ObservationProcessor(
            repository,
            ocr_engine=ocr_engine or OCREngine(),
            vision_analyzer=(
                VisionAnalyzer(vision_provider) if vision_provider is not None else None
            ),
            on_observation=on_observation,
        )
        self.image_processor = ImageProcessingService(
            on_processed=self.observation_processor.handle_processed_image,
        )
        self.capture_service = ScreenshotCaptureService(
            interval_seconds=interval_seconds,
            backend=backend,
            on_capture=self._handle_capture,
            on_error=on_capture_error,
            max_retries=max_retries,
        )
        self._owns_repository = False
        self._owned_vision_provider: VisionProvider | None = None

    @classmethod
    def from_environment(
        cls,
        *,
        interval_seconds: float = 60.0,
        on_observation: Callable | None = None,
        on_capture_error: ErrorHandler | None = None,
        max_retries: int = 3,
    ) -> "ScreenObserver":
        """Build PostgreSQL storage and optional local Ollama vision from env."""

        repository = PostgresScreenObservationRepository.from_environment()
        model = (
            os.environ.get("FOCUSPAW_VISION_MODEL", "").strip()
            or os.environ.get("VISION_MODEL", "").strip()
        )
        provider = None
        try:
            provider = OllamaVisionProvider(model=model) if model else None
            observer = cls(
                repository,
                interval_seconds=interval_seconds,
                vision_provider=provider,
                on_observation=on_observation,
                on_capture_error=on_capture_error,
                max_retries=max_retries,
            )
            observer._owned_vision_provider = provider
        except Exception:
            if provider is not None:
                close_provider = getattr(provider, "close", None)
                if callable(close_provider):
                    close_provider()
            repository.close()
            raise
        observer._owns_repository = True
        return observer

    def start(self, *, capture_immediately: bool = True) -> None:
        """Start configurable periodic capture."""

        self.capture_service.start(capture_immediately=capture_immediately)

    def pause(self) -> None:
        """Pause periodic capture."""

        self.capture_service.pause()

    def resume(self) -> None:
        """Resume periodic capture."""

        self.capture_service.resume()

    def capture_once(self) -> int:
        """Capture and process one batch, returning the changed-image count."""

        frames = self.capture_service.capture_once()
        try:
            # process_frames invokes the observation callback synchronously.
            processed = self.image_processor.process_frames(frames)
            return len(processed)
        finally:
            del frames

    def stop(self, timeout: float | None = 5.0) -> None:
        """Stop periodic capture and release the native capture context."""

        self.capture_service.stop(timeout=timeout)

    def close(self) -> None:
        """Stop capture and close owned persistence resources."""

        self.capture_service.close()
        if self._owned_vision_provider is not None:
            close_provider = getattr(self._owned_vision_provider, "close", None)
            if callable(close_provider):
                close_provider()
            self._owned_vision_provider = None
        if self._owns_repository:
            close_repository = getattr(self.observation_processor.repository, "close", None)
            if callable(close_repository):
                close_repository()
            self._owns_repository = False

    def _handle_capture(self, frames) -> None:
        """Process periodic frames one at a time to limit retained image data."""

        self.image_processor.handle_capture(frames)


__all__ = ["ScreenObserver"]
