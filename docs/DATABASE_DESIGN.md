# FocusPaw 2.0 Database Design

SQLite with SQLAlchemy 2.x is the initial persistent store. These are logical entities; implementation may consolidate tables where normalization and provenance remain clear. Persist source records and user edits, not every derived calculation. Version the schema before users depend on stored data; use Alembic when schema evolution begins.

## Domains and entities

### Observation

- **Application:** stable executable identity, display name, optional category, exclusion state, timestamps.
- **Category:** editable label and classification policy.
- **ActivityEvent:** immutable normalized observation/event type, observed time, application/session reference, minimal payload, collection source/version.
- **ActivitySession:** start/end bounds, app, active/idle/unknown type, end reason, observation-gap metadata. Duration derives from bounds; one open session at most per collector transaction.
- **ActivityContext:** structured interpreted activity/project/task/technology/category, confidence, evidence, analysis version, and state (`inferred`, `confirmed`, `rejected`, `superseded`).

### Memory

- **Memory:** common record with `id`, `memory_type`, content, optional structured JSON, confidence, source type, importance, status, `valid_from`, `valid_until`, created/updated timestamps, and optional superseded reference. Types: episodic, semantic, goal, project, pattern, preference.
- **MemorySource:** many-to-many provenance link from memory to activity events/sessions, analysis, user input, goal progress, report metric, or conversation message. Include relation role and optional minimized evidence reference.
- **MemoryRelation:** typed relationship between memory records (supports, updates, relates-to, part-of, contradicts).
- **MemoryConsolidationLog:** idempotency key, time range, source watermark, status, output references, and nonsensitive error metadata.

### Personal context

- **Project:** user-editable description, status, dates, last activity; links to tasks and memories.
- **Task:** title/details, status, deadline, priority, project reference, origin (user or inferred), confidence, confirmation state.
- **Goal:** title, description, type/frequency, target/unit, dates, status, priority; user-authored goal is authoritative.
- **GoalProgress:** append-only delta/value, period, source (`manual`, `inferred`, `confirmed`, `correction`), optional activity/memory link and correction reference.
- **UserPreference:** explicit or inferred preference, confidence/source, confirmation state, lifecycle and user edit history.

### Assistant and outputs

- **AIConversation / AIMessage:** conversation history with role/time and optional relevant memory links; support deletion/retention.
- **AIAnalysis:** validated structured output, provider/model/version, confidence and evidence references; provider output is not a confirmed fact.
- **Report / ReportMetric:** period/timezone, template/analytics version, generated time, deterministic numeric metrics, prose separately, and links to source memories/records.
- **PetState / Achievement:** later-phase presentation/gamification state, derived from authoritative activity/goals.
- **UserSetting:** typed configuration (monitoring, privacy, timezone, retention, AI choice); no plaintext provider secrets.

## Relationships

`Application 1—many ActivitySession`; `ActivitySession 1—many ActivityEvent`; `ActivitySession 0..many ActivityContext`; `Project 1—many Task`; project/task/goal can relate to many memories; `Goal 1—many GoalProgress`; `Memory many—many MemorySource`; `Memory many—many MemoryRelation`; `AIConversation 1—many AIMessage`; reports link to multiple metrics and memories.

Use foreign keys and indexes for time range, app, session, memory type/status/validity, project, goal, and provenance lookups. Enable SQLite foreign key enforcement. Apply transactions for session transitions, memory updates, and consolidation. Define deletion/retention behavior for linked data explicitly and honor user erasure requests.

## Memory retrieval readiness

Structured memory retrieval is first. Keep a stable memory ID and normalized type/content so later embeddings can reference it without changing domain identity. Embedding/vector storage, model, and index are deferred; do not add vector dependencies to the MVP without demonstrated need.

## Data handling rules

- Store UTC timestamps; use timezone-aware boundaries for daily/weekly/monthly queries and daylight-saving changes.
- Raw observations remain separate from generated/consolidated memories.
- Confidence and evidence attach to inferred context; confirmed/user-authored facts are explicit.
- Compute durations, rates, comparisons, and report numbers from structured records. AI may summarize but cannot supply authoritative metrics.
- Window titles are opt-in, filtered before storage, and governed by deletion/retention controls.
- Unknown intervals and collector gaps are not counted as active or idle time.
