from __future__ import annotations

from datetime import datetime, timedelta, timezone
from uuid import uuid4

from sqlalchemy import create_engine

from app.monitoring.activity_analyzer.analyzer import ActivityAnalyzer
from app.monitoring.activity_analyzer.classification import ActivityClassifier
from app.monitoring.activity_analyzer.correlation import ActivityCorrelationEngine
from app.monitoring.activity_analyzer.models import ActivityRecord
from app.monitoring.activity_analyzer.repository import SQLAlchemyActivityRecordRepository
from app.monitoring.models.collected_observation import CollectedObservation

START = datetime(2026, 12, 14, 9, 0, tzinfo=timezone.utc)


def observation(
    source: str,
    event_type: str,
    payload: dict,
    *,
    seconds: float = 0,
) -> CollectedObservation:
    return CollectedObservation(
        source=source,
        event_type=event_type,
        observed_at=START + timedelta(seconds=seconds),
        received_at=START + timedelta(seconds=seconds),
        payload=payload,
    )


class MemoryRepository:
    def __init__(self):
        self.records: dict[str, ActivityRecord] = {}

    def save(self, record: ActivityRecord) -> ActivityRecord:
        self.records[str(record.id)] = record.model_copy(deep=True)
        return record

    def get_latest_active(self) -> ActivityRecord | None:
        active = [record for record in self.records.values() if record.is_active]
        return max(active, key=lambda record: record.last_observed_at) if active else None


def test_classifier_uses_app_screen_and_developer_site_evidence() -> None:
    classifier = ActivityClassifier()
    items = [
        observation(
            "application",
            "application_switch",
            {
                "current_application": {
                    "name": "Visual Studio Code",
                    "process_name": "Code.exe",
                    "window_title": "FocusPaw",
                }
            },
        ),
        observation(
            "screen",
            "screen_observation",
            {
                "screen_type": "code_editor",
                "ocr_text": "def process_observation(): return result",
                "vision_summary": "Source code in an editor.",
            },
            seconds=5,
        ),
        observation(
            "browser",
            "browser_navigation",
            {
                "domain": "docs.python.org",
                "current_url": "https://docs.python.org/3/",
                "page_title": "Python documentation",
            },
            seconds=10,
        ),
    ]

    results = [classifier.classify(item) for item in items]

    assert all(result is not None for result in results)
    assert [result.category for result in results] == ["Development"] * 3
    assert results[0].applications == ("Visual Studio Code",)
    assert results[2].domains == ("docs.python.org",)
    assert results[1].confidence >= 0.7


def test_non_content_browser_identification_is_ignored() -> None:
    result = ActivityClassifier().classify(
        observation("browser", "browser_identified", {"browser_name": "Chrome"})
    )
    assert result is None


def test_collector_events_correlate_into_one_development_activity() -> None:
    ticks = iter([100.0, 120.0, 150.0, 160.0])
    clock = [START + timedelta(seconds=60)]
    repository = MemoryRepository()
    correlation = ActivityCorrelationEngine(monotonic_clock=lambda: next(ticks))
    analyzed = []
    analyzer = ActivityAnalyzer(
        repository,
        correlation=correlation,
        clock=lambda: clock[0],
        on_activity=analyzed.append,
    )

    first = analyzer.process_observation(
        observation(
            "application",
            "application_switch",
            {"current_application": {"name": "Visual Studio Code", "process_name": "Code.exe"}},
        )
    )
    second = analyzer.process_observation(
        observation(
            "screen",
            "screen_observation",
            {"screen_type": "code_editor", "ocr_text": "class ActivityAnalyzer"},
            seconds=20,
        )
    )
    third = analyzer.process_observation(
        observation(
            "browser",
            "browser_navigation",
            {"domain": "docs.python.org", "page_title": "Python documentation"},
            seconds=50,
        )
    )

    assert first.id == second.id == third.id
    assert third.category == "Development"
    assert third.applications == ["Visual Studio Code"]
    assert third.domains == ["docs.python.org"]
    assert third.sources == ["application", "screen", "browser"]
    assert third.source_counts == {"application": 1, "screen": 1, "browser": 1}
    assert third.duration_seconds == 50
    assert third.observation_count == 3
    assert len(analyzed) == 3

    clock[0] = START + timedelta(seconds=60)
    ended = analyzer.stop()
    assert ended is not None and ended.ended_at == clock[0]
    assert ended.duration_seconds == 60
    assert analyzer.stop() is None
    assert len([record for record in repository.records.values() if record.ended_at]) == 1


def test_category_change_closes_old_record_and_starts_new_activity() -> None:
    ticks = iter([10.0, 20.0])
    repository = MemoryRepository()
    analyzer = ActivityAnalyzer(
        repository,
        correlation=ActivityCorrelationEngine(monotonic_clock=lambda: next(ticks)),
        restore_active=False,
    )
    development = analyzer.process_observation(
        observation(
            "application",
            "application_switch",
            {"current_application": {"name": "PyCharm", "process_name": "pycharm64.exe"}},
        )
    )
    communication = analyzer.process_observation(
        observation(
            "application",
            "application_switch",
            {"current_application": {"name": "Slack", "process_name": "slack.exe"}},
            seconds=10,
        )
    )

    assert development.category == "Development"
    assert communication.category == "Communication"
    assert communication.id != development.id
    assert repository.records[str(development.id)].ended_at == communication.started_at
    assert repository.records[str(development.id)].duration_seconds == 10


def test_time_gap_splits_a_same_category_activity() -> None:
    ticks = iter([100.0, 501.0])
    repository = MemoryRepository()
    analyzer = ActivityAnalyzer(
        repository,
        correlation=ActivityCorrelationEngine(
            session_gap_seconds=300,
            monotonic_clock=lambda: next(ticks),
        ),
        restore_active=False,
    )
    payload = {"current_application": {"name": "Visual Studio Code", "process_name": "Code.exe"}}

    first = analyzer.process_observation(observation("application", "application_switch", payload))
    second = analyzer.process_observation(
        observation("application", "application_switch", payload, seconds=401)
    )

    assert first.id != second.id
    assert repository.records[str(first.id)].ended_at == first.last_observed_at
    assert second.started_at == START + timedelta(seconds=401)


def test_session_duration_hint_is_used_when_session_event_is_first_evidence() -> None:
    result = ActivityClassifier().classify(
        observation(
            "application",
            "application_session",
            {
                "application": {"name": "Visual Studio Code", "process_name": "Code.exe"},
                "session_start": START - timedelta(minutes=12),
                "session_end": START,
                "duration_seconds": 720,
            },
        )
    )
    assert result is not None
    assert result.duration_hint_seconds == 720
    assert result.session_start_hint == START - timedelta(minutes=12)


def test_sqlalchemy_repository_round_trips_records_and_active_state() -> None:
    engine = create_engine("sqlite+pysqlite:///:memory:")
    repository = SQLAlchemyActivityRecordRepository(engine=engine, create_schema=True)
    record = ActivityRecord(
        category="Development",
        title="Development: Visual Studio Code",
        description="Programming work inferred from code editor evidence.",
        started_at=START,
        last_observed_at=START + timedelta(seconds=5),
        duration_seconds=5,
        confidence=0.9,
        applications=["Visual Studio Code"],
        sources=["application", "screen"],
        source_counts={"application": 1, "screen": 2},
        evidence=["code editor application observed"],
        metadata={"correlation": "same_category_within_time_window"},
    )

    repository.save(record)
    loaded = repository.get_latest_active()

    assert loaded is not None
    assert loaded.id == record.id
    assert loaded.category == "Development"
    assert loaded.applications == ["Visual Studio Code"]
    assert loaded.source_counts == {"application": 1, "screen": 2}
    ended = loaded.model_copy(update={"ended_at": START + timedelta(seconds=8)})
    repository.save(ended)
    assert repository.get_latest_active() is None
    assert repository.list_recent(limit=1)[0].ended_at == ended.ended_at
    repository.close()
