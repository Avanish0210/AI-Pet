from datetime import date, datetime, timedelta, timezone

from sqlalchemy import create_engine
from sqlalchemy import event
from sqlalchemy.pool import StaticPool

from app.database.base import Base
from app.database.models.activity_record import ActivityRecordRow
from app.monitoring.activity_analyzer.models import ActivityRecord
from app.monitoring.memory_engine.repository import MemoryRepository
from app.monitoring.memory_engine.services import (
    MemoryContextBuilder, MemoryIngestionService, MemoryRetrievalService,
    MemoryQueryUnderstanding, MemoryRetentionService, MemorySummarizationService,
)
from app.monitoring.activity_analyzer.analyzer import ActivityAnalyzer
from app.monitoring.activity_analyzer.repository import SQLAlchemyActivityRecordRepository
from app.monitoring.observation_collector import ObservationCollector
from app.monitoring.models.screen_observation import ScreenObservation
from fastapi import FastAPI
from fastapi.testclient import TestClient
from app.monitoring.memory_engine.api import create_memory_router


def make_activity(*, category="Development", app="VS Code", started_at=None):
    now = started_at or datetime(2026, 12, 17, 9, tzinfo=timezone.utc)
    return ActivityRecord(category=category, title=f"{category}: {app}", description="Observed work session",
        started_at=now, last_observed_at=now, ended_at=now, duration_seconds=1800,
        confidence=0.8, observation_count=3, applications=[app], domains=["docs.python.org"],
        sources=["screen", "application", "browser"], evidence=["code editor application observed"])


def setup_repository():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine, tables=[ActivityRecordRow.__table__])
    repo = MemoryRepository(engine=engine)
    repo.create_schema()
    return repo


def persist_activity(repo, activity):
    row = ActivityRecordRow(id=activity.id, category=activity.category, title=activity.title,
            description=activity.description, started_at=activity.started_at, last_observed_at=activity.last_observed_at,
            ended_at=activity.ended_at, duration_seconds=activity.duration_seconds, confidence=activity.confidence,
            observation_count=activity.observation_count, applications=activity.applications, domains=activity.domains,
            sources=activity.sources, source_counts={}, evidence=activity.evidence, activity_metadata={})
    from sqlalchemy.orm import Session
    with Session(repo.engine) as session:
        session.add(row)
        session.commit()


def test_ingestion_is_idempotent_and_updates_activity():
    repo = setup_repository()
    service = MemoryIngestionService(repo)
    activity = make_activity()
    persist_activity(repo, activity)
    first = service.ingest(activity)
    second = service.ingest(activity)
    assert first.id == second.id
    assert len(repo.query_episodes()) == 1
    assert repo.list_semantic("VS Code")[0].occurrence_count == 1


def test_retrieval_filters_and_context_builder():
    repo = setup_repository()
    activity = make_activity()
    persist_activity(repo, activity)
    MemoryIngestionService(repo).ingest(activity)
    result = MemoryContextBuilder(MemoryRetrievalService(repo)).build("What did I do in VS Code?")
    assert len(result.episodic) == 1
    assert "Development" in result.context
    assert not result.insufficient_context
    assert MemoryRetrievalService(repo).aggregate_duration(application="VS Code")["duration_seconds"] == 1800


def test_period_summary_has_deterministic_fallback_and_references():
    repo = setup_repository()
    activity = make_activity()
    persist_activity(repo, activity)
    episode = MemoryIngestionService(repo).ingest(activity)
    class DisabledSummarizer:
        @staticmethod
        def summarize(_period, _episodes):
            return None

    summary = MemorySummarizationService(repo, timezone_name="Asia/Kolkata", llm=DisabledSummarizer()).summarize(
        "day", date(2026, 12, 17)
    )
    assert summary.supporting_memory_ids == [episode.id]
    assert "Development" in summary.content


def test_deletion_removes_unreferenced_derived_semantics():
    repo = setup_repository()
    activity = make_activity()
    persist_activity(repo, activity)
    episode = MemoryIngestionService(repo).ingest(activity)
    assert repo.delete_episode(episode.id)
    assert repo.query_episodes() == []
    assert repo.list_semantic("VS Code") == []


def test_collector_analyzer_memory_retrieval_pipeline():
    engine = create_engine("sqlite+pysqlite:///:memory:", connect_args={"check_same_thread": False}, poolclass=StaticPool)
    @event.listens_for(engine, "connect")
    def enable_foreign_keys(connection, _record):
        connection.execute("PRAGMA foreign_keys=ON")
    Base.metadata.create_all(engine, tables=[ActivityRecordRow.__table__])
    memory_repo = MemoryRepository(engine=engine)
    memory_repo.create_schema()
    ingestion = MemoryIngestionService(memory_repo)
    activity_repo = SQLAlchemyActivityRecordRepository(engine=engine)
    analyzer = ActivityAnalyzer(activity_repo, on_activity=ingestion.ingest)
    collector = ObservationCollector(on_activity_analysis=analyzer.process_observation)
    timestamp = datetime(2026, 12, 17, 9, tzinfo=timezone.utc)
    collector.collect(ScreenObservation.model_validate({
        "monitor_id": 1, "is_primary": True, "captured_at": timestamp,
        "dedupe_bucket": timestamp, "dedupe_fingerprint": "a" * 64,
        "source_image_hash": "b" * 64, "screen_width": 1280, "screen_height": 720,
        "screen_type": "code_editor", "ocr_text": "def build_memory(): return true",
    }))
    result = MemoryRetrievalService(memory_repo).search(category="Development")
    assert len(result.episodic) == 1
    assert result.episodic[0].sources == ["screen"]


def test_confirmed_natural_language_queries_have_no_residual_question_filters():
    parser = MemoryQueryUnderstanding("Asia/Kolkata")
    now = datetime(2026, 12, 17, 10, tzinfo=timezone.utc)
    today = parser.parse("what happened today", now=now)
    app_usage = parser.parse("application usage", now=now)
    vague = parser.parse("what was I doing", now=now)
    code_exe = parser.parse("how much time did I spend in Code.exe?", now=now)
    assert today["query"] is None
    assert app_usage["query"] is None and app_usage["intent"] == "application_usage"
    assert vague["query"] is None
    assert code_exe["application"] == "code"
    assert code_exe["intent"] == "activity_aggregation"


def test_query_understanding_temporal_ranges_and_comparison():
    parser = MemoryQueryUnderstanding("Asia/Kolkata")
    now = datetime(2026, 12, 17, 10, tzinfo=timezone.utc)
    absolute = parser.parse("what happened from 2026-12-10 to 2026-12-12", now=now)
    clock = parser.parse("what did I do today from 9am to 11am", now=now)
    compare = parser.parse("compare last week and this week", now=now)
    assert absolute["end"] - absolute["start"] == timedelta(days=3)
    assert clock["end"] - clock["start"] == timedelta(hours=2)
    assert compare["intent"] == "historical_comparison"
    assert len(compare["comparison"]) == 4


def test_retrieve_dispatches_aggregation_application_usage_and_comparison():
    repo = setup_repository()
    activity = make_activity()
    persist_activity(repo, activity)
    MemoryIngestionService(repo).ingest(activity)
    retrieval = MemoryRetrievalService(repo)
    aggregation = retrieval.retrieve("how much time did I spend coding?")
    usage = retrieval.retrieve("what applications did I use?")
    comparison = retrieval.retrieve("compare last week and this week")
    assert aggregation.intent == "activity_aggregation"
    assert aggregation.metrics["duration_seconds"] == 1800
    assert usage.intent == "application_usage"
    assert usage.metrics["application_usage"][0]["application"] == "VS Code"
    assert comparison.intent == "historical_comparison"
    assert comparison.metrics["first_period"]["activity_count"] == 0


def test_vague_today_and_activity_questions_retrieve_records():
    repo = setup_repository()
    activity = make_activity(started_at=datetime.now(timezone.utc))
    persist_activity(repo, activity)
    MemoryIngestionService(repo).ingest(activity)
    retrieval = MemoryRetrievalService(repo)
    today = retrieval.retrieve("what happened today")
    vague = retrieval.retrieve("what was I doing")
    assert len(today.episodic) == 1 and today.intent == "historical_activity"
    assert len(vague.episodic) == 1 and not vague.insufficient_context


def test_local_memory_api_returns_provenance_and_deletes_episode():
    repo = setup_repository()
    activity = make_activity()
    persist_activity(repo, activity)
    episode = MemoryIngestionService(repo).ingest(activity)
    api = FastAPI()
    api.state.memory_retrieval = MemoryRetrievalService(repo)
    api.state.memory_context_builder = MemoryContextBuilder(api.state.memory_retrieval)
    api.state.memory_retention = MemoryRetentionService(repo)
    api.include_router(create_memory_router())
    with TestClient(api) as client:
        response = client.get("/memory/search", params={"q": "Development"})
        assert response.status_code == 200
        assert response.json()["provenance"]
        removed = client.delete(f"/memory/episodes/{episode.id}")
        assert removed.status_code == 200
        assert client.get("/memory/search", params={"q": "Development"}).json()["insufficient_context"]

