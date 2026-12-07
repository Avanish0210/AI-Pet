# FocusPaw 2.0 Project Specification

## Product definition

FocusPaw is a local-first personal AI desktop companion that continuously observes user-authorized digital activity, interprets context with confidence and evidence, converts selected interpretations into persistent memories, and uses those memories to answer questions, track projects/goals, analyze behavior, and generate reports. It is neither only a screen-time tracker nor a generic chatbot: its context comes from its shared, inspectable memory system.

**Operating loop:** Observe → Understand → Remember → Assist.

## Users and initial platform

Initial target: single user on Windows 11. Design platform monitoring behind adapters so Linux/macOS can be considered later. The initial application is a PySide6 desktop client with a local SQLite database. It must remain useful when AI is unavailable.

## Functional systems

### 1. Observation Engine

- Detect foreground application/process, optional window title, app/window switches, timestamps, and session duration.
- Detect idle, return to activity, sleep, and resume through OS APIs; idle is not active use.
- Persist raw activity events and bounded sessions. Handle restart, interruption, and unknown windows without inventing missing time.
- Optional website monitoring through a future user-authorized browser integration; distinguish learning, documentation, social, entertainment, development, and general browsing when evidence supports it.
- Optionally infer project/task context from allowed app/title/workspace mappings and prior memories. Mark inference and confidence; permit correction.
- Provide visible start/pause/resume/stop, application and sensitive-window exclusions, collection preferences, export, retention, and deletion.

### 2. Intelligence and Analysis Engine

- Deterministic Python processing normalizes/deduplicates events, groups sessions, detects transitions, calculates durations, and associates applications.
- Rules and local AI may interpret activity into structured activity/project/task/category/technology fields with confidence, evidence, and analysis version.
- Cover activity, project, learning, productivity, and goal analysis.
- Keep analysis independent from memory persistence: analysis returns candidates; memory policy chooses whether to retain, update, or ask the user.
- Preserve observed facts vs inferred vs user-confirmed facts. Never promote low-confidence interpretation into stable user fact silently.

### 3. Persistent Memory Engine (central system)

Support episodic, semantic, goal, project, pattern, and preference memories. Memories have provenance, confidence/status, validity, and relationships; they are inspectable, updateable, correctable, and deletable. Short-term context covers current/recent activity and conversation; long-term memory covers historical activity, projects, goals, preferences, achievements, and patterns. Consolidation is background, idempotent, and linked to source observations. Raw observations are never replaced by summaries. Initial retrieval is structured SQLite; vector/semantic search is a later phase.

### 4. AI Companion Engine

Query path: understand query and intent → retrieve relevant memories → select/minimize context → provider inference → validate response → return answer with groundedness. Personal-history questions require retrieved records/memories. If evidence is missing or sparse, state that clearly. Conversational context supports follow-ups and can link to persistent memories; it does not override source facts.

### 5. Goals and tasks

Users create and edit projects, goals, and tasks; set priority/deadline; associate tasks/goals with projects; and record completion/progress. Observed activity can suggest progress but does not prove task completion. Keep inferred and confirmed progress distinct and allow user confirmation/correction. Support daily, weekly, monthly, and long-term goals.

### 6. Reports and analytics

Generate configurable daily reports and weekly/monthly summaries from the same memory infrastructure used by chat. Include activity, project/task and learning summaries, application/time distribution, goal status, achievements, trends, comparisons, and recommendations where evidence supports them. Numeric facts must be computed from structured records; save reports with period, timezone, source/version links, and AI prose separately.

### 7. Desktop experience and pet

PySide6 UI includes dashboard/current activity/recent memories, AI chat, memory explorer with correction/deletion, reports, goals/tasks, settings, and notifications. The floating pet, emotions, animation, customization, levels, achievements, and experience are later-phase features driven by actual events and preferences. UI is an interaction layer, not the intelligence/data source.

## Technology and constraints

- Python 3.12 or compatible stable release; PySide6; SQLite; SQLAlchemy 2.x; pytest.
- Ollama is the default AI provider; local model discovery/selection, connectivity and availability checks, structured output, configurable parameters, and failure handling. Do not assume a model exists or download without consent. No paid AI subscription required.
- Provider abstraction permits later integrations. Do not send activity data to cloud providers without explicit user configuration and consent.
- Background monitoring, processing, reports, and AI must not block UI. Use a limited set of QThread/worker jobs and a scheduler when needed; support cancellation and graceful shutdown.
- Do not introduce microservices, a vector database, or a web dashboard in the MVP.

## Privacy and trust

Local-first raw records and memories; transparent monitoring; pause/resume; exclusions; configurable window-title capture; data export/retention/deletion; minimize AI context; protect sensitive data in logs. Never implement keylogging, password/credential collection, hidden surveillance, or continuous screenshot recording. Screenshots are not enabled by default.

## Non-functional requirements

Reliable restart recovery and idempotent processing; responsive desktop; reproducible analytics; inspectable memory provenance; replaceable platform/provider adapters; typed, modular, testable code; graceful behavior when monitoring or AI is unavailable.

## Explicitly deferred

Browser extension/history integration, website classification, embeddings/vector retrieval, cloud sync, additional AI providers, GitHub/calendar/IDE integrations, advanced predictions/scheduling, multi-device support, and pet gamification. Introduce only in the roadmap phase with privacy review and a concrete need.
