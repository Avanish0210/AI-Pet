# FocusPaw 2.0 Development Roadmap

Build in sequence and review each phase's exit criteria before moving forward. This redefinition phase is documentation-only; the next task is Phase 1.

## Phase 0 — Project redefinition (complete)

Replace the previous screen-time/productivity plan with a coherent Observe → Understand → Remember → Assist specification. Define modular-monolith boundaries, provenance-aware memory model, normalized database proposal, privacy decisions, and dependencies between milestones.

**Deliverables:** README, PROJECT_SPECIFICATION, ARCHITECTURE, DATABASE_DESIGN, MEMORY_ARCHITECTURE, DEVELOPMENT_ROADMAP, TECHNICAL_DECISIONS.

## Phase 1 — Observation Engine

Implement Windows application/foreground-window and idle/sleep/resume detection; raw event/session storage; visible monitor controls; exclusions; restart/gap handling; activity history. Window titles configurable and filtered before persistence. Website monitoring remains deferred.

**Exit:** app switches and idle intervals are accurate within documented polling bounds; no unobserved time is invented; pause/resume/restart work; excluded data is not stored; no keystrokes/passwords/screenshots; failures degrade to unknown rather than crash. Unit and repository integration tests plus a Windows smoke test.

## Phase 2 — Processing and Intelligence

Normalize/deduplicate raw events; derive sessions and deterministic durations; add app categories and structured context detection for project/task/activity/technology. Start with rules and user mappings; add local AI interpretation where needed. Store candidate outputs with evidence, confidence, version, and confirmation status.

**Exit:** processing is repeatable/idempotent; analysis never writes memories directly; corrections can update classification; unknown evidence remains unknown.

## Phase 3 — Persistent Memory Engine

Implement episodic, semantic, goal, project, pattern, and preference memory; provenance links and relations; short/long logical layers; structured retrieval; extraction, updating, deduplication, consolidation, confirmation, correction, deletion, and user memory explorer groundwork.

**Exit:** memories survive restart, retrieve by time/project/type/status, cite source observations, avoid duplicate consolidation, and support edits/deletion with linked data handled correctly. Pattern claims require sufficient support.

## Phase 4 — AI Companion

Provider interface and Ollama adapter; local model discovery/selection/connection checks; query understanding and intent; memory retrieval/context selection; structured prompting; response validation; conversational history and follow-ups.

**Exit:** no paid provider required; no model auto-download; AI is asynchronous; personal-history answers use retrieved memory; missing evidence is disclosed; numerical claims are validated against structured records; mocked provider tests cover errors and output validation.

## Phase 5 — Reports and Analytics

Deterministic daily/weekly/monthly metrics, goal/project/learning/productivity analysis, comparisons, scheduled report generation, saved reports with source/version references, and AI summaries/recommendations grounded in Memory Engine retrieval.

**Exit:** numbers are reproducible from records; report period/timezone and gaps are explicit; reports share memory infrastructure with chat; generated prose cannot override metrics.

## Phase 6 — Desktop Interface

PySide6 dashboard, AI chat, memory explorer, goals/tasks, reports, settings, monitoring status and notifications. Run I/O/AI/long work off the UI thread. Add accessible empty, error, privacy, and correction states.

**Exit:** navigation and controls work; UI remains responsive; users can inspect/correct/delete memories and control collection; monitoring state is always visible.

## Phase 7 — AI Pet

Floating movable/hideable pet, animations/emotional states, customization, notifications, experience/levels/achievements. Driven by actual events and opt-in preferences; no punitive/guilt mechanics.

## Phase 8 — Advanced Memory and Intelligence

Only after structured retrieval is evaluated: embeddings, vector store (ChromaDB/FAISS/SQLite extension selection based on measured needs), hybrid retrieval/ranking, longer-term patterns, recommendations, cautious predictions and smart scheduling. Preserve canonical memory and provenance links.

## Phase 9 — Advanced Integrations

Evaluate user-authorized browser integration, GitHub/calendar/IDE/learning integrations, exports, optional cloud sync, additional providers, and multi-device support. Each requires a specific use case, consent design, and privacy review. These are not MVP requirements.

## Implementation conventions

- Python type hints, PEP 8, small focused modules, public API docstrings.
- Domain logic is independent of Qt, Win32, SQLAlchemy, and provider SDKs.
- Deterministic calculations before LLM interpretation; injected fakes/mocks for tests.
- Tests cover monitoring, processing, memory provenance/consolidation/retrieval/correction/deletion, goals, AI grounding, and reports as phases introduce them.
- No test requires a real model; never capture real keystrokes as test input.
- Update documentation with behavior. Do not claim a feature works before implementing and verifying it.
