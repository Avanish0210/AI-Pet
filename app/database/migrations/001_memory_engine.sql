-- FocusPaw Memory Engine schema. Apply after activity_records exists.
CREATE TABLE IF NOT EXISTS episodic_memories (
    id UUID PRIMARY KEY,
    activity_id UUID NOT NULL UNIQUE REFERENCES activity_records(id) ON DELETE CASCADE,
    description TEXT NOT NULL,
    category VARCHAR(40) NOT NULL,
    applications JSON NOT NULL DEFAULT '[]'::json,
    domains JSON NOT NULL DEFAULT '[]'::json,
    project VARCHAR(255),
    started_at TIMESTAMPTZ NOT NULL,
    ended_at TIMESTAMPTZ,
    duration_seconds DOUBLE PRECISION NOT NULL,
    evidence JSON NOT NULL DEFAULT '[]'::json,
    sources JSON NOT NULL DEFAULT '[]'::json,
    confidence DOUBLE PRECISION NOT NULL,
    created_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_episodic_memories_started ON episodic_memories(started_at);
CREATE INDEX IF NOT EXISTS ix_episodic_memories_category_started ON episodic_memories(category, started_at);

CREATE TABLE IF NOT EXISTS semantic_memories (
    id UUID PRIMARY KEY,
    memory_key VARCHAR(512) NOT NULL UNIQUE,
    content TEXT NOT NULL,
    category VARCHAR(80) NOT NULL,
    confidence DOUBLE PRECISION NOT NULL,
    first_observed_at TIMESTAMPTZ NOT NULL,
    last_observed_at TIMESTAMPTZ NOT NULL,
    occurrence_count INTEGER NOT NULL DEFAULT 1,
    created_at TIMESTAMPTZ NOT NULL,
    updated_at TIMESTAMPTZ NOT NULL
);
CREATE INDEX IF NOT EXISTS ix_semantic_memories_category ON semantic_memories(category);

CREATE TABLE IF NOT EXISTS daily_memory_summaries (
    id UUID PRIMARY KEY,
    period_type VARCHAR(12) NOT NULL,
    period_start TIMESTAMPTZ NOT NULL,
    period_end TIMESTAMPTZ NOT NULL,
    timezone_name VARCHAR(80) NOT NULL,
    content TEXT NOT NULL,
    memory_ids JSON NOT NULL DEFAULT '[]'::json,
    source_fingerprint VARCHAR(64) NOT NULL,
    generated_at TIMESTAMPTZ NOT NULL,
    CONSTRAINT uq_memory_summary_period UNIQUE(period_type, period_start)
);
CREATE INDEX IF NOT EXISTS ix_memory_summary_period ON daily_memory_summaries(period_start);

CREATE TABLE IF NOT EXISTS memory_relationships (
    semantic_memory_id UUID NOT NULL REFERENCES semantic_memories(id) ON DELETE CASCADE,
    episodic_memory_id UUID NOT NULL REFERENCES episodic_memories(id) ON DELETE CASCADE,
    PRIMARY KEY(semantic_memory_id, episodic_memory_id)
);
CREATE TABLE IF NOT EXISTS summary_memory_relationships (
    summary_id UUID NOT NULL REFERENCES daily_memory_summaries(id) ON DELETE CASCADE,
    episodic_memory_id UUID NOT NULL REFERENCES episodic_memories(id) ON DELETE CASCADE,
    PRIMARY KEY(summary_id, episodic_memory_id)
);
