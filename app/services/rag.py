from __future__ import annotations

from app.database.manager import db
from app.domain.activity import Activity
from app.domain.activity_query_filters import ActivityQueryFilters
from app.domain.visit_preferences import VisitPreferences


class RAGService:
    """Thin query façade: turn VisitPreferences into an ActivityQueryFilters lookup."""

    def retrieve_activities_for_preferences(self, preferences: VisitPreferences, *, ingest_batch_id: str) -> list[Activity]:
        """Return Activity rows for `ingest_batch_id` that satisfy the preference filters."""
        filters = ActivityQueryFilters(
            ingest_batch_id=ingest_batch_id,
            city_or_area=preferences.city_or_area,
            visit_window=preferences.visit_window,
            parsed_visit_window=preferences.parsed_visit_window,
            budget_max_amount=preferences.budget.max_amount if preferences.budget else None,
            age=preferences.age,
            dayparts=preferences.dayparts,
            interests=preferences.interests,
            family_friendly=preferences.family_friendly,
            accessibility_tags=preferences.accessibility_tags,
            hard_excludes=preferences.hard_excludes,
        )
        return db.activities.query_activities(filters)
