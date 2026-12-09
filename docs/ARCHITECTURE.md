# FocusPaw 2.0 Architecture

## System shape

FocusPaw is a modular monolith, initially a single-user local Windows desktop application. Its core pipeline is:

```text
OS/browser-authorized signals
  → Observation → Raw event storage → Deterministic processing
  → Context analysis (rules/local AI) → Memory extraction/consolidation
  → Structured memory store → Retrieval → AI Companion / Reports / UI
```

The Analysis Engine returns structured interpretations; it does not write memories. The Memory Engine decides what to retain, update, relate, or request user confirmation for. The assistant and reports retrieve from the same memory infrastructure. Raw observations remain available as evidence and are not replaced by summaries.

## Logical modules and responsibilities

| Module | Responsibility | Boundary |
|---|---|---|
| `core` | Shared typed events, interfaces, errors, safe logging | No feature-specific rules |
| `monitoring` | Foreground app/window, idle, sleep/resume signals and lifecycle controls | OS adapters emit neutral observations; no AI interpretation |
| `processing` | Normalize timestamps, deduplicate, merge sessions, calculate durations | Deterministic and repeatable |
| `intelligence` | Categorize and infer activity/project/task/technology context with confidence/evidence | Outputs candidate analysis; does not persist user facts directly |
| `memory` | Typed memory policy, provenance, links, retrieval, correction, consolidation, deletion | Authoritative context service shared across features |
| `goals` | User-authored goals/tasks, deadlines, progress and confirmation workflows | Inferred progress remains separate from confirmed progress |
| `analytics` | Reproducible metrics and comparisons from records | Numerical facts never come from LLM generation |
| `ai` | Query/intent orchestration, context selection, prompts, validation, provider adapters | Provider-agnostic; personal-history answers require retrieved evidence |
| `reports` | Scheduled/manual report composition using analytics and memory retrieval | Stores source/version links; AI prose is separate from metrics |
| `database` | SQLAlchemy models, repositories, transactions, migrations | No product policy or UI concerns |
| `privacy` | Consent/settings, exclusions, retention, export, deletion, minimization | Applied before persistence and external provider calls |
| `scheduler` | Limited periodic consolidation/report jobs and orderly lifecycle | Bounded work; graceful shutdown/recovery |
| `desktop` | PySide6 dashboard, chat, memory explorer, goals, settings, pet, notifications | Calls services; no direct SQL or blocking inference |
| `app` | Composition root, config, logging, startup and dependency wiring | Connects modules; no business logic |

## Proposed structure

```text
app/
  main.py
  config.py
  core/                 # events, exceptions, interfaces, logging
  monitoring/
    platform/windows/   # Windows APIs; future adapters only when implemented
  processing/
  intelligence/
  memory/
    retrieval/          # structured retrieval initially
    vector/             # later phase; no empty implementation now
  goals/
  analytics/
  ai/
    providers/          # Ollama first; optional providers later
  reports/
  database/
    models/ repositories/ migrations/
  scheduler/
  privacy/
  desktop/
    dashboard/ settings/ notifications/ pet/
tests/
docs/
scripts/
README.md
PROJECT_SPECIFICATION.md
ARCHITECTURE.md
DATABASE_DESIGN.md
MEMORY_ARCHITECTURE.md
DEVELOPMENT_ROADMAP.md
TECHNICAL_DECISIONS.md
.env.example
```

This is a target organization, not a request to generate empty modules now. Create modules as their phase begins. Consider `src/` packaging during Phase 1 without changing conceptual boundaries.

## Background execution

Keep the GUI thread for interaction and rendering. Use a small number of managed workers/queues for monitoring and bounded processing. Qt-integrated work can use QThread; scheduled consolidation and reports can use APScheduler or equivalent when those phases arrive. AI queries run asynchronously. Define cancellation, backpressure, shutdown, and restart recovery; do not create one thread per job.

## Platform observation

Windows foreground-window APIs identify the active window; OS last-input APIs determine idle duration. `psutil` may enrich process details but does not identify the foreground window. Win32 code stays behind platform-neutral interfaces. Unavailable/protected window metadata becomes an unknown observation and must not crash collection. Sleep/resume and monitoring gaps bound or split sessions; never fill unobserved time by assumption.

Website observation is an optional Chrome extension integration with explicit user authorization. It transmits only minimized active-tab metadata after URL filtering and domain exclusions; incognito pages are skipped. Window-title collection is configurable and privacy-filtered. Project/task inference may use allowed app/title/workspace mappings, but every inference carries confidence and evidence and can be corrected.

## Cross-cutting invariants

- Store UTC timestamps; derive local reporting periods with an explicit timezone.
- Raw observed facts, AI inferences, user-confirmed facts, and report prose have distinct provenance/status.
- Apply app/window exclusions before persistence; minimize title and query-context retention.
- No keylogging, credential capture, hidden surveillance, or default screenshot capture.
- Graceful pause/resume and shutdown; adapter/provider failures do not corrupt raw data.
- Repository and provider interfaces allow deterministic tests with fakes/mocks.
