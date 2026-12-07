# FocusPaw 2.0 Memory Architecture

## Purpose

Memory is the shared context layer for the AI Companion, reports, analytics, and project/goal understanding. It converts selected, evidence-backed analysis into durable user context. Raw activity data is evidence; a memory is a meaningful, qualified interpretation or user-authored fact. They are different records with explicit links.

## Memory categories

| Type | Content | Typical authority |
|---|---|---|
| Episodic | Dated activities and experiences, duration, project/task/category | Observed or inferred, source-linked |
| Semantic | Relatively stable facts (learning a technology, project description) | Inferred with confidence or user-confirmed; updateable |
| Goal | Objectives, deadlines, progress and completion history | Goal definition user-authored; inferred progress marked separately |
| Project | Technologies, stage, tasks, milestones, blockers, last activity | Mixed; user can correct and confirm |
| Pattern | Trends over a defined period with supporting records | Computed/inferred, confidence and sample sufficiency required |
| Preference | Schedule, category, notifications, report/style preferences | Explicit input preferred; inferred preferences require confidence and correction controls |

Common memory attributes: stable ID, type, content/structured fields, confidence, provenance, importance, status, valid time range, created/updated times, and relations. Status distinguishes candidate/inferred, confirmed, rejected, superseded, and deleted according to retention policy.

## Short-term and long-term layers

- **Short-term working context:** current activity, recent sessions, current project/task hypothesis, recent conversation and retrieved records. Bounded and replaceable; it is not a separate truth store.
- **Long-term memory:** historical episodic records, semantic facts, projects, goals, patterns, preferences, and reports. Stored durably in SQLite.
- Consolidation promotes useful recent context to long-term memory only when policy permits. It does not delete raw events or source sessions.

## Observe-to-memory lifecycle

1. **Observe:** collect minimal, authorized app/window/idle signals and save raw event/session facts with timestamps.
2. **Process:** normalize, deduplicate, and compute durations deterministically; mark gaps and unknown intervals.
3. **Analyze:** produce structured candidate activity/project/task interpretations. Include evidence references, confidence, and analyzer version. No direct memory writes.
4. **Select:** memory policy filters duplicates, sensitivity, confidence, usefulness, and confirmation requirements.
5. **Persist/link:** create or update the appropriate memory and provenance links in one transaction. Idempotency keys prevent duplicate consolidation.
6. **Review/correct:** user can inspect, confirm, edit, reject, or delete a memory. Corrections update relationships/status and remain distinguishable from original inference.
7. **Retrieve/assist:** structured query selects relevant memories and supporting sources; context is minimized before AI use. Answer validation checks support and numerical claims.

## Confidence, provenance, and non-fabrication

Observed facts are not the same as interpretations. A context or memory should carry the kind of source (OS observation, deterministic calculation, AI inference, user input, or user confirmation), source IDs, confidence where meaningful, and analyzer/model version. Do not silently turn uncertain activity into a permanent fact. AI answers about user history require retrieval and should disclose insufficient evidence; numerical values come from deterministic queries, not language model estimates.

Pattern memories require adequate records and a defined time window; store sample size/support and confidence so later review can reject weak conclusions. Goal progress inferred from activity is a suggestion until confirmed. Corrections must be propagated or invalidate dependent summaries/memories as appropriate.

## Consolidation

Consolidation runs in bounded background batches. Define stable idempotency keys from source watermark/time window and policy version. Generated memories link to every relevant source activity and context record. On retry, update/skip the same result rather than duplicating it. Retain errors without sensitive payload. Raw event retention and memory retention are separate user-controlled decisions.

## Retrieval

Phase 3 begins with indexed structured queries: time range, memory type, project, goal status, category, and explicit text matching where appropriate. Retrieval returns memory plus provenance/status/validity and relevant deterministic metrics. Phase 8 may add embeddings and hybrid ranking behind a retrieval interface. Vector results must still resolve to canonical memory IDs and source records; embeddings never become authority.

## Deletion and privacy

Memory explorer supports inspect, correct, and delete. Erasing a memory also handles relations and derived outputs according to documented policy; source observations may remain only if the user has not requested their erasure. Export and retention controls cover both raw data and derived memories. Window titles and sensitive snippets are opt-in and minimized. Provider context is the smallest set needed for the query; external transmission requires explicit configuration/consent.
