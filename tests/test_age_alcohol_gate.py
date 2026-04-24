"""Deterministic SPARQL business-rule test: a minor asking about pubs must
get zero alcohol-serving venues, enforced in the query layer regardless of
what the LLM produced. Relocated out of the E2E file because this exercise
does not need the uvicorn subprocess — it hits the in-process activity store.
"""
from __future__ import annotations

from datetime import date
from uuid import uuid4

from app.database.manager import db
from app.domain.activity import Activity
from app.domain.date_range import DateRange
from app.domain.visit_preferences import VisitPreferences
from app.services.rag import RAGService


def test_age_alcohol_hard_gate_excludes_under_21_pubs() -> None:
    ingest_batch_id = "gate-test"
    weekend_start = date(2026, 4, 25)
    weekend_end = date(2026, 4, 26)
    db.activities.save_activity(
        Activity(
            id=str(uuid4()),
            canonical_title="Rooftop Whiskey Bar",
            description="Craft cocktail lounge",
            city="SoHo",
            area="SoHo",
            category="pub",
            date="this weekend",
            start_date=weekend_start,
            end_date=weekend_end,
            dayparts=["evening"],
            interest_tags=["pubs", "drinks"],
            age_min=21,
            alcohol_served=True,
            source_id="s1",
            source_document_ids=["s1"],
            ingest_batch_id=ingest_batch_id,
            conversation_id="c1",
        )
    )
    db.activities.save_activity(
        Activity(
            id=str(uuid4()),
            canonical_title="Contemporary Art Museum",
            description="Gallery with evening hours",
            city="SoHo",
            area="SoHo",
            category="museum",
            date="this weekend",
            start_date=weekend_start,
            end_date=weekend_end,
            dayparts=["evening"],
            interest_tags=["pubs", "art"],
            age_min=0,
            alcohol_served=False,
            source_id="s2",
            source_document_ids=["s2"],
            ingest_batch_id=ingest_batch_id,
            conversation_id="c1",
        )
    )

    minor = VisitPreferences(
        city_or_area="SoHo",
        visit_window="this weekend",
        parsed_visit_window=DateRange(start=weekend_start, end=weekend_end),
        interests=["pubs"],
        age=17,
        is_complete=True,
    )
    results = RAGService().retrieve_activities_for_preferences(
        minor, ingest_batch_id=ingest_batch_id
    )

    titles = sorted(a.canonical_title for a in results)
    assert titles == ["Contemporary Art Museum"], "minor must not see alcohol-serving venues"
    assert all(a.alcohol_served is False for a in results)
