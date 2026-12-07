# FocusPaw 2.0 Technical Decisions

Decisions made during Phase 0. Revisit with evidence when the relevant implementation phase begins.

| Decision | Choice | Reason / revisit point |
|---|---|---|
| Product center | Observe → Understand → Remember → Assist; Memory Engine is shared context | Assistant, reports, and analytics must share grounded user history |
| Application shape | Modular monolith | Keeps local desktop deployment maintainable; no microservices need |
| Initial platform | Windows 11 with OS adapter boundary | Matches initial target while preserving future platform replacement |
| UI/runtime | PySide6 desktop | Required interaction surface; workers keep GUI responsive |
| Database | SQLite + SQLAlchemy 2.x | Local-first and suitable for initial single-user data; revisit if scale/sync requires |
| Retrieval | Structured SQLite first; vector search later | Provenance and deterministic filtering are foundational; evaluate semantic retrieval after Phase 3 |
| AI default | Ollama local provider behind abstraction | No paid subscription requirement; model availability and hardware vary |
| Model acquisition | Discover/check installed models; never auto-download | Avoid unexpected bandwidth, storage, or hardware cost |
| Facts vs inference | Separate observed, inferred, and user-confirmed states with evidence/confidence | Prevent uncertain interpretation from becoming user truth |
| Analysis vs memory | Analysis emits candidate structured results; memory policy persists or asks for confirmation | Maintains clean responsibility boundary and correction workflow |
| Statistics | Python/SQL deterministic calculations; AI explains only | Prevent fabricated durations, counts, or percentages |
| Raw data vs memory | Store separately; memories link to sources | Summaries do not replace auditable observations |
| Reports and chat | Both retrieve through the same Memory Engine | One source of context and consistent grounding |
| HTTP API | No FastAPI in initial plan | Local UI can call application services directly; add an adapter only for a concrete process/client boundary |
| Background work | Small managed worker set; QThread for Qt integration; scheduler when periodic jobs arrive | Avoid GUI blocking without oversharding threads |
| Privacy defaults | Local storage; titles off unless opted in; no keylogging/credentials/hidden collection/screenshots by default | Minimize sensitive collection and retain user control |
| Website tracking | Optional future authorized browser integration | App identity alone cannot establish website meaning |

## Open implementation questions

- Package layout (`app/` vs `src/focuspaw/`) and dependency/build tool: choose during Phase 1 scaffolding.
- Poll interval, idle threshold, and session gap tolerance: measure on Windows and document tradeoffs during Phase 1.
- Memory confidence thresholds and whether low-risk episodic candidates can be retained automatically: define with testable policy during Phases 2–3; user confirmation remains necessary for stable personal facts and inferred goal completion.
- Data retention defaults and export format: design in Phase 1 before collecting durable user data.
- Exact pattern sample sufficiency thresholds: define alongside analytics and validate rather than assert from sparse history.
- Ollama model choices and hardware requirements: inspect installed models and actual machine capacity in Phase 4; no model is assumed.
- Alembic adoption timing: schema must be versioned before persistent releases; add migration tooling when the first evolving schema is introduced.
