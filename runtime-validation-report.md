# Runtime Validation Report

**Generated**: 2026-12-10  
**Target**: `C:\Users\LENOVO\OneDrive\Desktop\AI-Pet`  
**Scope**: Screen, application, and browser observation through the shared collector. The Activity Analyzer implementation itself is out of scope.

## Summary

| Step | Status | Exit code | Details |
|---|---|---:|---|
| API startup | PASS | n/a | Uvicorn started on loopback; `/openapi.json` returned HTTP 200. |
| Python tests | PASS | 0 | `pytest -q`: 69 passed. |
| Extension tests | PASS | 0 | `npm test`: 4 passed; service worker syntax check passed. |
| Screen persistence | PASS | 0 | Synthetic observation inserted, read back from local PostgreSQL, and deleted. |
| Browser end-to-end | PASS | 0 | Chromium settings UI → active tab → live FastAPI → BrowserObserver → collector → test Activity Analyzer. |
| Overall | NEEDS_SIGNOFF | — | The data-flow paths work with synthetic inputs; actual desktop capture, Tesseract OCR, and a real vision model were not validated. |

## Flow coverage

1. **Screen** — synthetic RGB frame → image optimization/change detection → synthetic OCR and vision providers → structured observation → repository → collector. Confirmed the collector payload excludes image bytes. A separate PostgreSQL round-trip verified actual row persistence and cleanup.
2. **Application** — deterministic foreground-app sequence → switch/session events and duration tracking → collector. No live window metadata was collected.
3. **Browser** — Chromium extension options UI enabled against a local test page containing a synthetic sensitive query → sanitized active-tab snapshot → live FastAPI endpoint → browser events → collector → test Activity Analyzer. The sensitive query was absent downstream.

The browser extension's privacy tests and a separate Python integration test also verified its URL filtering and API authentication boundary.

## Fixes made

- One-shot image-processing callbacks now propagate OCR/persistence errors instead of reporting a successful capture after silently dropping the observation.
- `ScreenObserver.from_environment()` now closes its owned Ollama client and repository when closed.
- The extension now reports non-success HTTP responses and network failures in its service-worker console without logging page URLs, titles, or tokens; it still does not queue browsing data.

## Environment and gaps

- **Python**: 69 tests passed. One existing Starlette/httpx deprecation warning was emitted by `TestClient`.
- **Node.js**: available (`v22.13.1`); extension unit tests passed.
- **Playwright/Chromium**: installed and used for the local extension-to-FastAPI E2E flow.
- **PostgreSQL**: local connection succeeded; the synthetic record was removed after verification.
- **Docker**: unavailable because the Docker engine was not running; not needed because the local PostgreSQL service was available.
- **Tesseract**: executable unavailable. OCR flow was exercised with a deterministic fake OCR provider, so OCR accuracy and real Tesseract installation/language data remain unverified.
- **Ollama vision**: no local models are installed. A deterministic fake vision provider validated request/response parsing and pipeline wiring; model quality and inference remain unverified.
- **Live desktop capture**: deliberately not run, to avoid reading or retaining the user's actual screen. MSS capture and live Win32 foreground-window metadata therefore remain unverified on this machine.
- **Lifecycle integration**: browser observation is wired into the FastAPI composition root. Screen and application observers expose the required collector callbacks but still need to be created and started/stopped by explicit desktop monitoring controls; there is no desktop monitoring UI/lifecycle in this repository yet. They are intentionally not auto-started.
- **Activity Analyzer**: not implemented yet; validation used a test sink to confirm collected envelopes are forwarded.

## Verdict

The three observation paths and their shared event contract work with synthetic inputs, and the browser extension was exercised against the live local API in Chromium. The database write/read/delete path also passed. Do not treat this as hardware/model acceptance: install Tesseract and a local vision-capable Ollama model, then explicitly enable monitoring to validate actual screen and foreground-window capture.
