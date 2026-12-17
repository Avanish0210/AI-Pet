"""Transactional SQLAlchemy persistence and structured retrieval for memories."""
from __future__ import annotations

import os
import uuid
from datetime import datetime, timezone

from sqlalchemy import Engine, String, and_, create_engine, delete, func, or_, select
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session

from app.database.models.activity_record import ActivityRecordRow
from app.database.models.memory import (
    DailyMemorySummaryRow, EpisodicMemoryRow, SemanticMemoryRow,
    semantic_episode_links, summary_episode_links,
)
from app.monitoring.activity_analyzer.models import ActivityRecord
from app.monitoring.memory_engine.models import EpisodicMemory, MemorySummary, SemanticMemory


def _aware(value: datetime | None) -> datetime | None:
    if value is not None and (value.tzinfo is None or value.utcoffset() is None):
        return value.replace(tzinfo=timezone.utc)
    return value


_APPLICATION_ALIASES = {
    "code": ("code", "code.exe", "visual studio code", "vs code", "vscode", "vscodium"),
    "chrome": ("chrome", "chrome.exe", "google chrome"),
    "edge": ("edge", "edge.exe", "msedge.exe", "microsoft edge"),
    "firefox": ("firefox", "firefox.exe"),
    "pycharm": ("pycharm", "pycharm64.exe"),
    "slack": ("slack", "slack.exe"),
    "teams": ("teams", "teams.exe", "microsoft teams"),
}


def _application_predicate(value: str):
    canonical = value.casefold().strip()
    aliases = _APPLICATION_ALIASES.get(canonical, (canonical,))
    return or_(*(func.lower(EpisodicMemoryRow.applications.cast(String)).like(f"%{alias.casefold()}%")
                 for alias in aliases))


class MemoryRepository:
    def __init__(self, database_url: str | None = None, *, engine: Engine | None = None, create_schema: bool = False):
        if engine is None:
            raw = database_url or os.environ.get("DATABASE_URL")
            if not raw:
                raise ValueError("DATABASE_URL is required for memory persistence")
            url = make_url(raw)
            if url.get_backend_name() != "postgresql":
                raise ValueError("Memory Engine uses the configured PostgreSQL database")
            if url.drivername == "postgresql":
                url = url.set(drivername="postgresql+psycopg")
            engine = create_engine(url, pool_pre_ping=True)
        self.engine = engine
        if create_schema:
            self.create_schema()

    @classmethod
    def from_environment(cls, *, create_schema: bool = True) -> "MemoryRepository":
        return cls(create_schema=create_schema)

    def create_schema(self) -> None:
        # Ensure the existing activity table is present before creating its FK.
        ActivityRecordRow.__table__.create(self.engine, checkfirst=True)
        from app.database.base import Base
        Base.metadata.create_all(self.engine, tables=[
            EpisodicMemoryRow.__table__, SemanticMemoryRow.__table__,
            DailyMemorySummaryRow.__table__, semantic_episode_links, summary_episode_links,
        ])

    def upsert_episode(self, activity: ActivityRecord, *, project: str | None = None) -> EpisodicMemory:
        now = datetime.now(timezone.utc)
        with Session(self.engine) as s, s.begin():
            if s.get(ActivityRecordRow, activity.id) is None:
                raise ValueError(f"Activity {activity.id} is not persisted")
            row = s.scalar(select(EpisodicMemoryRow).where(EpisodicMemoryRow.activity_id == activity.id))
            if row is None:
                row = EpisodicMemoryRow(id=uuid.uuid4(), activity_id=activity.id, created_at=now)
                s.add(row)
            row.description = f"{activity.title}. {activity.description}"[:4000]
            row.category = activity.category
            row.applications = list(activity.applications)
            row.domains = list(activity.domains)
            row.project = project or _project_hint(activity)
            row.started_at = activity.started_at
            row.ended_at = activity.ended_at
            row.duration_seconds = activity.duration_seconds
            row.evidence = list(activity.evidence)
            row.sources = list(activity.sources)
            row.confidence = activity.confidence
            s.flush()
            return self._episode_model(row)

    def update_semantic_facts(self, episode: EpisodicMemory) -> list[SemanticMemory]:
        # Only repeated, directly observed entities become facts; no inferred habits.
        facts = [("application", app.casefold(), f"The user used {app} during {episode.category.lower()} activity.") for app in episode.applications]
        facts += [("domain", domain.casefold(), f"The user visited {domain}.") for domain in episode.domains]
        facts += [("project", episode.project.casefold(), f"The user worked on project {episode.project}.")] if episode.project else []
        desired_keys = {f"{kind}:{entity}" for kind, entity, _ in facts}
        now = datetime.now(timezone.utc)
        output = []
        with Session(self.engine) as s, s.begin():
            linked_ids = s.execute(select(semantic_episode_links.c.semantic_memory_id).where(
                semantic_episode_links.c.episodic_memory_id == episode.id)).scalars().all()
            for semantic_id in linked_ids:
                old = s.get(SemanticMemoryRow, semantic_id)
                if old is not None and old.memory_key not in desired_keys:
                    s.execute(delete(semantic_episode_links).where(semantic_episode_links.c.semantic_memory_id == old.id,
                        semantic_episode_links.c.episodic_memory_id == episode.id))
                    remaining = s.scalar(select(func.count()).select_from(semantic_episode_links).where(
                        semantic_episode_links.c.semantic_memory_id == old.id)) or 0
                    if remaining: old.occurrence_count = remaining
                    else: s.delete(old)
            for kind, entity, content in facts:
                key = f"{kind}:{entity}"
                row = s.scalar(select(SemanticMemoryRow).where(SemanticMemoryRow.memory_key == key).with_for_update())
                if row is None:
                    row = SemanticMemoryRow(id=uuid.uuid4(), memory_key=key, content=content, category=kind,
                        confidence=episode.confidence, first_observed_at=episode.started_at,
                        last_observed_at=episode.started_at, occurrence_count=0, created_at=now, updated_at=now)
                    s.add(row)
                row.last_observed_at = max(_aware(row.last_observed_at), episode.started_at)
                row.first_observed_at = min(_aware(row.first_observed_at), episode.started_at)
                row.confidence = max(row.confidence, episode.confidence)
                row.updated_at = now
                # The association insert uses SQL Core directly, so make a new
                # semantic row visible to the FK before inserting its link.
                s.flush()
                exists = s.execute(select(semantic_episode_links.c.semantic_memory_id).where(and_(
                    semantic_episode_links.c.semantic_memory_id == row.id,
                    semantic_episode_links.c.episodic_memory_id == episode.id))).first()
                if not exists:
                    s.execute(semantic_episode_links.insert().values(semantic_memory_id=row.id, episodic_memory_id=episode.id))
                s.flush()
                row.occurrence_count = s.scalar(select(func.count()).select_from(semantic_episode_links).where(
                    semantic_episode_links.c.semantic_memory_id == row.id)) or 1
                output.append(self._semantic_model(s, row))
        return output

    def query_episodes(self, *, start: datetime | None = None, end: datetime | None = None,
        category: str | None = None, application: str | None = None, project: str | None = None,
        domain: str | None = None, query: str | None = None, limit: int = 50) -> list[EpisodicMemory]:
        if limit < 1 or limit > 500: raise ValueError("limit must be between 1 and 500")
        stmt = select(EpisodicMemoryRow).order_by(EpisodicMemoryRow.started_at.desc()).limit(limit)
        if start: stmt = stmt.where(EpisodicMemoryRow.started_at >= start)
        if end: stmt = stmt.where(EpisodicMemoryRow.started_at < end)
        if category: stmt = stmt.where(func.lower(EpisodicMemoryRow.category) == category.casefold())
        if application: stmt = stmt.where(_application_predicate(application))
        if domain: stmt = stmt.where(func.lower(EpisodicMemoryRow.domains.cast(String)).like(f"%{domain.casefold()}%"))
        if project: stmt = stmt.where(func.lower(EpisodicMemoryRow.project).contains(project.casefold()))
        if query:
            terms = [token for token in query.casefold().split() if token]
            matches = []
            for token in terms:
                term = f"%{token}%"
                matches.extend((func.lower(EpisodicMemoryRow.description).like(term),
                    func.lower(EpisodicMemoryRow.category).like(term), func.lower(EpisodicMemoryRow.project).like(term),
                    func.lower(EpisodicMemoryRow.applications.cast(String)).like(term),
                    func.lower(EpisodicMemoryRow.domains.cast(String)).like(term)))
            if matches:
                stmt = stmt.where(or_(*matches))
        with Session(self.engine) as s:
            return [self._episode_model(row) for row in s.scalars(stmt).all()]

    def list_semantic(self, query: str | None = None, limit: int = 20) -> list[SemanticMemory]:
        stmt = select(SemanticMemoryRow).order_by(SemanticMemoryRow.occurrence_count.desc()).limit(limit)
        if query: stmt = stmt.where(func.lower(SemanticMemoryRow.content).like(f"%{query.casefold()}%"))
        with Session(self.engine) as s: return [self._semantic_model(s, row) for row in s.scalars(stmt).all()]

    def aggregate_duration(self, *, start: datetime | None = None, end: datetime | None = None,
        category: str | None = None, application: str | None = None,
        project: str | None = None, domain: str | None = None) -> dict[str, float | int]:
        stmt = select(func.coalesce(func.sum(EpisodicMemoryRow.duration_seconds), 0.0),
                      func.count(EpisodicMemoryRow.id))
        if start: stmt = stmt.where(EpisodicMemoryRow.started_at >= start)
        if end: stmt = stmt.where(EpisodicMemoryRow.started_at < end)
        if category: stmt = stmt.where(func.lower(EpisodicMemoryRow.category) == category.casefold())
        if application: stmt = stmt.where(_application_predicate(application))
        if domain: stmt = stmt.where(func.lower(EpisodicMemoryRow.domains.cast(String)).like(f"%{domain.casefold()}%"))
        if project: stmt = stmt.where(func.lower(EpisodicMemoryRow.project).like(f"%{project.casefold()}%"))
        with Session(self.engine) as session:
            seconds, count = session.execute(stmt).one()
            return {"duration_seconds": float(seconds or 0), "activity_count": int(count)}

    def upsert_summary(self, period_type: str, start: datetime, end: datetime, zone: str,
        content: str, memories: list[EpisodicMemory], fingerprint: str) -> MemorySummary:
        now = datetime.now(timezone.utc)
        with Session(self.engine) as s, s.begin():
            row = s.scalar(select(DailyMemorySummaryRow).where(and_(DailyMemorySummaryRow.period_type == period_type,
                DailyMemorySummaryRow.period_start == start)).with_for_update())
            if row is None:
                row = DailyMemorySummaryRow(id=uuid.uuid4(), period_type=period_type, period_start=start,
                    period_end=end, timezone_name=zone, content=content, memory_ids=[], source_fingerprint=fingerprint, generated_at=now)
                s.add(row)
            if row.source_fingerprint != fingerprint or row.content != content:
                row.period_end, row.timezone_name, row.content = end, zone, content
                row.memory_ids = [str(m.id) for m in memories]
                row.source_fingerprint, row.generated_at = fingerprint, now
                s.execute(delete(summary_episode_links).where(summary_episode_links.c.summary_id == row.id))
            if not row.memory_ids:
                row.memory_ids = [str(m.id) for m in memories]
            s.flush()
            for memory in memories:
                link = s.execute(select(summary_episode_links.c.summary_id).where(and_(
                    summary_episode_links.c.summary_id == row.id,
                    summary_episode_links.c.episodic_memory_id == memory.id))).first()
                if not link:
                    s.execute(summary_episode_links.insert().values(summary_id=row.id, episodic_memory_id=memory.id))
            return MemorySummary(id=row.id, period_type=row.period_type, period_start=_aware(row.period_start),
                period_end=_aware(row.period_end), timezone_name=row.timezone_name, content=row.content,
                supporting_memory_ids=[uuid.UUID(x) for x in row.memory_ids], generated_at=_aware(row.generated_at))

    def list_summaries(self, *, start: datetime, end: datetime) -> list[MemorySummary]:
        with Session(self.engine) as s:
            rows = s.scalars(select(DailyMemorySummaryRow).where(DailyMemorySummaryRow.period_start >= start,
                DailyMemorySummaryRow.period_start < end).order_by(DailyMemorySummaryRow.period_start.desc())).all()
            return [MemorySummary(id=r.id, period_type=r.period_type, period_start=_aware(r.period_start),
                period_end=_aware(r.period_end), timezone_name=r.timezone_name, content=r.content,
                supporting_memory_ids=[uuid.UUID(x) for x in r.memory_ids], generated_at=_aware(r.generated_at)) for r in rows]

    def get_summary_fingerprint(self, period_type: str, start: datetime) -> tuple[str, MemorySummary] | None:
        with Session(self.engine) as s:
            row = s.scalar(select(DailyMemorySummaryRow).where(
                DailyMemorySummaryRow.period_type == period_type,
                DailyMemorySummaryRow.period_start == start))
            if row is None: return None
            model = MemorySummary(id=row.id, period_type=row.period_type, period_start=_aware(row.period_start),
                period_end=_aware(row.period_end), timezone_name=row.timezone_name, content=row.content,
                supporting_memory_ids=[uuid.UUID(x) for x in row.memory_ids], generated_at=_aware(row.generated_at))
            return row.source_fingerprint, model

    def delete_episode(self, memory_id: uuid.UUID) -> bool:
        with Session(self.engine) as s, s.begin():
            row = s.get(EpisodicMemoryRow, memory_id)
            if row is None: return False
            semantic_ids = s.execute(select(semantic_episode_links.c.semantic_memory_id).where(
                semantic_episode_links.c.episodic_memory_id == memory_id)).scalars().all()
            summaries = [summary for summary in s.scalars(select(DailyMemorySummaryRow)).all()
                         if str(memory_id) in (summary.memory_ids or [])]
            s.delete(row)
            # Remove unsupported derived material; summaries with remaining refs are regenerated.
            for semantic_id in semantic_ids:
                sem = s.get(SemanticMemoryRow, semantic_id)
                if sem is None:
                    continue
                s.execute(delete(semantic_episode_links).where(semantic_episode_links.c.semantic_memory_id == sem.id,
                    semantic_episode_links.c.episodic_memory_id == memory_id))
                count = s.scalar(select(func.count()).select_from(semantic_episode_links).where(semantic_episode_links.c.semantic_memory_id == sem.id)) or 0
                if not count: s.delete(sem)
            for summary in summaries:
                # Deleting a source also deletes its derived summary text so it
                # cannot retain information after the supporting record is gone.
                s.execute(delete(summary_episode_links).where(summary_episode_links.c.summary_id == summary.id))
                s.delete(summary)
            return True

    def delete_episodes_before(self, cutoff: datetime) -> int:
        """Apply configured retention while removing all derived records safely."""
        cutoff = _aware(cutoff)
        with Session(self.engine) as session:
            ids = session.scalars(select(EpisodicMemoryRow.id).where(EpisodicMemoryRow.started_at < cutoff)).all()
        return sum(1 for memory_id in ids if self.delete_episode(memory_id))

    def close(self): self.engine.dispose()

    @staticmethod
    def _episode_model(row):
        return EpisodicMemory(id=row.id, activity_id=row.activity_id, description=row.description, category=row.category,
            applications=row.applications or [], domains=row.domains or [], project=row.project,
            started_at=_aware(row.started_at), ended_at=_aware(row.ended_at), duration_seconds=row.duration_seconds,
            evidence=row.evidence or [], sources=row.sources or [], confidence=row.confidence, created_at=_aware(row.created_at))

    @staticmethod
    def _semantic_model(session, row):
        ids = session.scalars(select(semantic_episode_links.c.episodic_memory_id).where(
            semantic_episode_links.c.semantic_memory_id == row.id)).all()
        return SemanticMemory(id=row.id, content=row.content, category=row.category, supporting_memory_ids=ids,
            confidence=row.confidence, first_observed_at=_aware(row.first_observed_at), last_observed_at=_aware(row.last_observed_at),
            occurrence_count=row.occurrence_count, created_at=_aware(row.created_at), updated_at=_aware(row.updated_at))


def _project_hint(activity: ActivityRecord) -> str | None:
    # Use explicit project metadata only; avoid guessing project names from arbitrary screen text.
    value = activity.metadata.get("project")
    return str(value)[:255] if isinstance(value, str) and value.strip() else None

