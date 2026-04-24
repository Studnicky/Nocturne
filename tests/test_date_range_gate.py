"""Unit tests for the SPARQL date-range overlap gate wired into
ActivityRepository.query_activities. The gate activates whenever
ActivityQueryFilters.parsed_visit_window is populated; otherwise the
legacy substring CONTAINS on the human-readable :date literal fires."""
from __future__ import annotations

from datetime import date
from uuid import uuid4

from app.database.manager import db
from app.domain.activity import Activity
from app.domain.activity_query_filters import ActivityQueryFilters
from app.domain.date_range import DateRange


_INGEST_BATCH_ID = "date-gate-test"
_CONVERSATION_ID = "c-date-gate"


def _activity(
    *,
    title: str,
    date_str: str,
    start_date: date | None,
    end_date: date | None,
) -> Activity:
    return Activity(
        id=str(uuid4()),
        canonical_title=title,
        description="stub",
        city="New York",
        area="SoHo",
        category="museum",
        date=date_str,
        start_date=start_date,
        end_date=end_date,
        source_id=f"src-{title}",
        source_document_ids=[f"doc-{title}"],
        ingest_batch_id=_INGEST_BATCH_ID,
        conversation_id=_CONVERSATION_ID,
    )


def test_date_range_gate_returns_overlapping_activity_only() -> None:
    activity_a = _activity(
        title="A",
        date_str="2026-04-25/2026-04-26",
        start_date=date(2026, 4, 25),
        end_date=date(2026, 4, 26),
    )
    activity_b = _activity(
        title="B",
        date_str="2026-05-10",
        start_date=date(2026, 5, 10),
        end_date=date(2026, 5, 10),
    )
    db.activities.save_activity(activity_a)
    db.activities.save_activity(activity_b)

    filters = ActivityQueryFilters(
        ingest_batch_id=_INGEST_BATCH_ID,
        parsed_visit_window=DateRange(start=date(2026, 4, 24), end=date(2026, 4, 27)),
    )
    results = db.activities.query_activities(filters)

    titles = sorted(a.canonical_title for a in results)
    assert titles == ["A"]


def test_date_range_gate_selects_second_activity_when_window_moves() -> None:
    activity_a = _activity(
        title="A",
        date_str="2026-04-25/2026-04-26",
        start_date=date(2026, 4, 25),
        end_date=date(2026, 4, 26),
    )
    activity_b = _activity(
        title="B",
        date_str="2026-05-10",
        start_date=date(2026, 5, 10),
        end_date=date(2026, 5, 10),
    )
    db.activities.save_activity(activity_a)
    db.activities.save_activity(activity_b)

    filters = ActivityQueryFilters(
        ingest_batch_id=_INGEST_BATCH_ID,
        parsed_visit_window=DateRange(start=date(2026, 5, 1), end=date(2026, 5, 20)),
    )
    results = db.activities.query_activities(filters)

    titles = sorted(a.canonical_title for a in results)
    assert titles == ["B"]


def test_contains_fallback_fires_when_parsed_visit_window_absent() -> None:
    """When only the free-text visit_window is provided, the legacy
    substring CONTAINS on ?date remains the gate."""
    weekend_activity = _activity(
        title="Weekend",
        date_str="this weekend",
        start_date=None,
        end_date=None,
    )
    weekday_activity = _activity(
        title="Weekday",
        date_str="next tuesday",
        start_date=None,
        end_date=None,
    )
    db.activities.save_activity(weekend_activity)
    db.activities.save_activity(weekday_activity)

    filters = ActivityQueryFilters(
        ingest_batch_id=_INGEST_BATCH_ID,
        visit_window="this weekend",
    )
    results = db.activities.query_activities(filters)

    titles = sorted(a.canonical_title for a in results)
    assert titles == ["Weekend"]
