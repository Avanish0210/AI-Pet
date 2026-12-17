# FocusPaw 2.0

FocusPaw is a local-first personal AI desktop companion that observes permitted digital activity, interprets it with explicit uncertainty, stores user-controlled persistent memories, and uses those memories to answer questions and generate reports.

**Core loop:** Observe → Understand → Remember → Assist.

![alt text](Architecture.png)

## Status

Screenshot capture, image processing, OCR, local vision analysis, structured PostgreSQL screen observations, foreground application metadata observation, browser observation, the shared Observation Collector, deterministic Activity Analyzer, Memory Engine, and the AI Brain text/voice API are implemented. The desktop UI and continuous/background voice interaction remain future work.

## Principles

- Memory is shared infrastructure for the assistant, analytics, and reports.
- Raw observations, inferences, user-confirmed facts, and generated summaries remain distinguishable and traceable to evidence.
- Deterministic code calculates durations and statistics. AI interprets validated, minimized context and must not invent personal history.
- Structured activity and memory records share the configured PostgreSQL database; vector search remains optional until a demonstrated retrieval need.
- Monitoring is visible, local by default, configurable, pausable, and erasable. No keylogging, credential capture, or hidden monitoring; screenshot capture is explicit and never automatic.
- Build a modular monolith. Keep platform and AI providers behind replaceable interfaces.

## Planned technology

Python 3.12+, PySide6, PostgreSQL, SQLAlchemy 2.x, pytest, and optional local Ollama integration. Initial target: Windows 11. Do not assume a model is installed or download one without consent.

## Project documents

- [Project specification](PROJECT_SPECIFICATION.md)
- [Architecture](ARCHITECTURE.md)
- [Database design](DATABASE_DESIGN.md)
- [Memory architecture](MEMORY_ARCHITECTURE.md)
- [Development roadmap](DEVELOPMENT_ROADMAP.md)
- [Technical decisions](TECHNICAL_DECISIONS.md)

## Screenshot capture (Phase 1)

The capture module uses `mss` to capture each monitor as RGB bytes in RAM. It does not write screenshots to disk. `capture_once()` returns monitor frames for direct processing; periodic capture can hand frames to an `on_capture` processor callback. After that callback returns, the capture worker releases its frame references.

```python
from app.monitoring.screenshot_capture import ScreenshotCaptureService

service = ScreenshotCaptureService(interval_seconds=30, on_capture=image_processor.accept_frames)
service.start()  # explicit opt-in; first capture is immediate
service.pause()  # pause periodic capture
service.resume()
service.stop()
```

Importing or constructing the service does not capture. One reusable MSS context serves repeated captures; RGB buffers are validated before downstream processing. Black or malformed frames are retried (3 retries by default, configurable with `max_retries`), and a final failure is logged and raised/reported through `on_error`. Install the dependency with `venv\Scripts\python.exe -m pip install -r requirements.txt`.

## Image processing (Phase 2)

Connect the screenshot service directly to the processor:

```python
from app.monitoring.image_processing import ImageProcessingService
from app.monitoring.screenshot_capture import ScreenshotCaptureService

image_processor = ImageProcessingService(on_processed=ocr_or_vision_handler)
capture_service = ScreenshotCaptureService(
    interval_seconds=30,
    on_capture=image_processor.handle_capture,
)
```

The processor uses OpenCV for thumbnail-based change detection and Pillow for resizing and in-memory PNG optimization. First frames and significant changes are emitted; unchanged frames are skipped. Tunable settings include `max_dimension`, `comparison_size`, `min_changed_ratio`, and `pixel_delta_threshold`. No image files are created.

## OCR integration (Phase 3)

OCR consumes the optimized PNG bytes in RAM and returns text, confidence, word boxes, and grouped line regions. `on_result` is the handoff point for the Observation Processor:

```python
from app.monitoring.ocr_engine import OCREngine
from app.monitoring.image_processing import ImageProcessingService

ocr_engine = OCREngine(language="eng", on_result=observation_processor.handle_ocr_result)
image_processor = ImageProcessingService(on_processed=ocr_engine.handle_processed_image)
```

The default backend streams PNG bytes to the Tesseract executable through stdin and parses TSV text from stdout, so OCR does not create temporary image files. Install Tesseract OCR separately and ensure its executable and language data are available. `TesseractOCRBackend(tesseract_cmd=r"C:\path\to\tesseract.exe")` can set a non-default executable path. OCR results remain in memory unless the downstream Observation Processor chooses to persist structured text.

## Vision model integration (Phase 4)

Vision analysis runs through a local Ollama model. Select a vision-capable model already installed in Ollama; FocusPaw does not download models automatically. Configure it with `FOCUSPAW_VISION_MODEL` or pass a model name directly. The default Ollama URL is loopback-only; remote endpoints require explicit `allow_remote=True` because screenshots may contain private information.
Set `FOCUSPAW_VISION_TIMEOUT_SECONDS` to adjust the Ollama request timeout (default: 300 seconds).

```python
from app.monitoring.image_processing import ImageProcessingService
from app.monitoring.ocr_engine import OCREngine
from app.monitoring.screenshot_capture import ScreenshotCaptureService
from app.monitoring.vision_analyzer import OllamaVisionProvider, VisionAnalyzer

vision = VisionAnalyzer(
    OllamaVisionProvider(model="gemma4"),
    on_result=observation_processor.handle_vision_result,
)
ocr = OCREngine(on_result=observation_processor.handle_ocr_result)

def analyze_changed_image(image):
    ocr_result = ocr.process(image)
    vision.analyze(image, ocr_result)

image_processor = ImageProcessingService(on_processed=analyze_changed_image)
capture = ScreenshotCaptureService(on_capture=image_processor.handle_capture)
```

The analyzer sends the processed image and bounded OCR text to Ollama and validates a structured response describing screen type, visual elements, context, and confidence. It skips unchanged image hashes, low-change frames, and per-monitor calls inside a configurable cooldown. `force=True` bypasses these gates when an explicit analysis is needed. Screenshots and model responses are not saved by this module.

## Observation processing (Phase 5)

Set `DATABASE_URL` to a PostgreSQL connection string, for example `postgresql+psycopg://user:password@localhost:5432/focuspaw`. Initialize the initial table schema explicitly, then connect the processor as the image-processing callback:

```python
from app.database.repositories.screen_observation import PostgresScreenObservationRepository
from app.monitoring.image_processing import ImageProcessingService
from app.monitoring.observation_processor import ObservationProcessor
from main import observation_collector

repository = PostgresScreenObservationRepository.from_environment(create_schema=True)
observation_processor = ObservationProcessor(
    repository,
    ocr_engine=ocr,
    vision_analyzer=vision,
    on_observation=observation_collector.collect,
)
image_processor = ImageProcessingService(on_processed=observation_processor.handle_processed_image)
```

The processor validates timestamps, monitor identity, OCR regions, visual elements, and confidence with Pydantic; filters empty/noise-only results; and deduplicates matching content within a configurable time bucket. PostgreSQL stores text, visual descriptions, confidence, coordinates, and metadata only. Screenshot pixels are represented by a SHA-256 digest and are not persisted. The processed screen record is passed to the shared Observation Collector after it is saved.

## Shared Observation Collector

[`app/monitoring/observation_collector.py`](app/monitoring/observation_collector.py) accepts validated `ScreenObservation` records and the dataclass events from Application and Browser Observation. It wraps each in a `CollectedObservation` with a source, event type, UTC observation/receipt timestamps, and JSON-serializable payload. The collector has no repository: screen records remain stored by the Screen Observation PostgreSQL repository, and all three sources pass through the same callback to Activity Analysis.

```python
from main import app, observation_collector
from app.monitoring.application_observation import ApplicationObserver
from app.monitoring.screen_observer import ScreenObserver

# FastAPI configures ActivityAnalyzer automatically when DATABASE_URL is set.
application_observer = ApplicationObserver(on_event=observation_collector.collect)
screen_observer = ScreenObserver.from_environment(on_observation=observation_collector.collect)
```

FastAPI wires browser and foreground application events to the shared collector during startup. Screenshot capture is also wired, but starts only when `ENABLE_SCREENSHOTS=true`; it remains disabled by default. `FOCUSPAW_APPLICATION_OBSERVATION_ENABLED` can disable foreground application polling. All observers are stopped during FastAPI shutdown.

FastAPI creates ActivityAnalyzer from `DATABASE_URL` during startup, routes normalized envelopes through `process_observation`, and closes active records on shutdown. If no database URL is configured, application polling stays disabled and activity analysis is unavailable.

## Activity Analyzer

[`app/monitoring/activity_analyzer/`](app/monitoring/activity_analyzer/) coordinates classification, correlation, duration tracking, and persistence. Its deterministic classifier considers application/process metadata, screen type, OCR and vision summaries, browser domains, and page titles. It assigns categories such as `Development`, `Research`, `Communication`, `Writing`, `Design`, `Media`, `Browsing`, `System`, and `Other`, with confidence and compact evidence attached to each record.

Observations with the same category are correlated while they arrive within the default five-minute session gap. Duration uses `time.monotonic()` between observations, plus source session-duration hints when available. The SQLAlchemy repository writes records to `activity_records` in the existing `DATABASE_URL` database and restores the latest active activity after restart. It does not store another copy of raw source observations.

## Memory Engine

[`app/monitoring/memory_engine/`](app/monitoring/memory_engine/) receives saved Activity Analyzer records through its callback. Ingestion upserts one episodic memory per activity ID, so activity updates and startup reconciliation do not create duplicate episodes. Repeated observed applications, domains, and explicit project metadata are represented as semantic facts linked to supporting episodes. No project name is guessed from screen text.

Memory tables live in the same PostgreSQL database as `activity_records`. They are initialized during application startup and can also be created with the SQL migration in [`app/database/migrations/001_memory_engine.sql`](app/database/migrations/001_memory_engine.sql). Daily, weekly, and monthly summaries preserve their episode references. A configured local Ollama model may summarize facts; when it is unavailable, the service generates a deterministic summary from stored categories, durations, and application names. Set `FOCUSPAW_MEMORY_MODEL` to enable Ollama and `FOCUSPAW_TIMEZONE` to interpret calendar periods. Summaries are regenerated only when their source fingerprint changes.

`MemoryRetrievalService.search()` supports date bounds, category, application, domain, project, and keyword filters. Natural query retrieval dispatches factual activity totals, application-use totals, and recognized week/month comparisons to SQL-backed aggregation. Results include the parsed intent, timezone, date bounds, supporting IDs, metrics, and warnings; this is a retrieval contract, not an AI-generated answer. The loopback-only FastAPI endpoints are `GET /memory/search?q=...`, `GET /memory/context?q=...`, `GET /memory/summary?period=day|week|month&anchor=YYYY-MM-DD`, and `DELETE /memory/episodes/{memory_id}`. Date parsing handles common relative periods, weekdays, ISO dates/ranges, and clock ranges. For other custom ranges, use `MemoryRetrievalService.search()` with explicit UTC bounds. Vector search and fuzzy/typo matching are not implemented. Set `FOCUSPAW_MEMORY_RETENTION_DAYS` to a positive number to remove older episodic and derived memory records at startup; zero retains them indefinitely. The FastAPI app exposes the ingestion, retrieval, context, summary, and retention services on `app.state` for future chat integration.

## Application observation

Application observation reads only the foreground window handle/title and process metadata (name, PID, and executable path). It does not capture screenshots, read window contents, inspect browser pages, or monitor keyboard/mouse input. `psutil` and Windows-only `pywin32` are already listed in `requirements.txt`.

```python
from main import observation_collector
from app.monitoring.application_observation import (
    ApplicationObservationConfig,
    ApplicationObserver,
)

observer = ApplicationObserver(
    config=ApplicationObservationConfig(poll_interval_seconds=1.0),
    on_event=observation_collector.collect,
)
observer.start()
# On application shutdown:
observer.stop()  # emits the final application session, if one is active
```

Events are `ApplicationSwitchEvent`, `WindowChangeEvent`, and `ApplicationSessionEvent`. App identity is based on executable path (or process name/PID when unavailable), so switching windows in the same app emits only a window-change event. Session durations use `time.monotonic()` and cumulative totals are available from `observer.cumulative_usage_seconds`. A missing or inaccessible foreground window ends the active session; the next valid window starts a new baseline. The shared collector converts these dataclasses into the same source-tagged envelope used for screen and browser events.

Windows foreground metadata cannot establish whether a person is actively using a foreground app during an idle period. This module deliberately avoids querying keyboard/mouse activity, so durations represent foreground-app time between valid observations, not confirmed hands-on time.

## Browser observation (Chrome extension)

The Manifest V3 extension is in [`extensions/chrome-browser-observer`](extensions/chrome-browser-observer). It starts disabled and reads only the active tab's web URL/title through the Chrome Tabs API. It has no content script, cookies, form access, history access, screenshot, OCR, or input permissions. It skips incognito tabs and excluded domains, removes URL fragments and sensitive query parameters, and does not queue browsing data when the backend is unavailable.

The Python receiver is `POST /api/browser-observation/events` in the FastAPI app. It accepts requests only from loopback, the configured Chrome extension origin, and a matching bearer token. Start the backend on loopback:

```powershell
uvicorn main:app --host 127.0.0.1 --port 8000
```

Load the extension directory as an unpacked extension in Chrome. Copy its displayed extension ID, set `FOCUSPAW_BROWSER_EXTENSION_ID` to that ID, and set `FOCUSPAW_BROWSER_EXTENSION_TOKEN` to a random token of at least 32 characters before starting the backend. The token can be generated locally with `python -c "import secrets; print(secrets.token_urlsafe(32))"`. In the extension options, paste the same token, set excluded domains if needed, and enable observation. Optional backend settings are `FOCUSPAW_BROWSER_OBSERVATION_ENABLED=false`, `FOCUSPAW_BROWSER_EXCLUDED_DOMAINS=example.com,private.example`, and `FOCUSPAW_BROWSER_STALE_TIMEOUT_SECONDS=90`.

The Python observer emits dataclasses for browser identification, active-tab changes, navigation, and website-usage sessions. Sessions use monotonic durations and end at the last authenticated heartbeat after disconnect, so offline time is not charged. Browser events flow through the shared Observation Collector and reach the injected Activity Analyzer when configured. No additional database is used.

## AI Agent Brain

[`app/brain/`](app/brain/) provides the conversational layer over Memory Engine. It classifies requests, retrieves personal history through the existing memory service, puts evidence and provenance into a bounded prompt, streams text, and returns structured intent, date range, timezone, metrics, warnings, and provenance. Conversation turns are ephemeral, capped, and expire after an idle period; they are not written to long-term memory. Personal-history answers use retrieved evidence and acknowledge missing or insufficient data.

The Brain currently uses Ollama only. Brain, Memory summaries, and Vision analysis share `FOCUSPAW_OLLAMA_BASE_URL`; their model names are configured independently because the vision model must support images. Configure models already installed in Ollama; FocusPaw does not download them. Other LLM providers can be added later behind the provider interface. Loopback-only routes are `GET /brain/health`, `POST /brain/chat`, `POST /brain/chat/stream` (Server-Sent Events), `POST /brain/voice`, and `WS /brain/ws`. The WebSocket supports streamed text, push-to-talk WAV input, optional returned WAV output, cancellation, and query replacement. Continuous listening and desktop interaction capture are not implemented.

Example local configuration:

```dotenv
FOCUSPAW_BRAIN_MODEL=qwen2.5:7b
FOCUSPAW_MEMORY_MODEL=qwen3:8b
FOCUSPAW_VISION_MODEL=qwen2.5vl:3b
FOCUSPAW_OLLAMA_BASE_URL=http://127.0.0.1:11434
```

Voice is implemented as a separate local [Voice Engine](docs/VOICE_ENGINE.md). With `FOCUSPAW_VOICE_ENGINE_ENABLED=true` and local STT/TTS models configured, the backend starts a continuous VAD listener at startup: speech is transcribed and sent to the Brain automatically, and replies are spoken without a play button. It can interrupt playback when new speech is detected and starts Piper sentence playback as Brain text streams. Voice capture remains disabled until explicitly enabled; models are not downloaded automatically. The desktop UI can connect to `WS /voice/ws` to display text/status and send an explicit interrupt.
