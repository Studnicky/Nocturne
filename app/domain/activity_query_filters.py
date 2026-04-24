from __future__ import annotations

from pydantic import Field

from app.domain.date_range import DateRange
from app.domain.strict_model import StrictModel


class ActivityQueryFilters(StrictModel):
    """Parameter object for ActivityRepository.query_activities. Callers build
    this explicitly so call-sites never juggle ten keyword args inline."""

    ingest_batch_id: str
    city_or_area: str | None = None
    visit_window: str | None = None
    parsed_visit_window: DateRange | None = None
    budget_max_amount: float | None = None
    age: int | None = None
    dayparts: list[str] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    family_friendly: bool | None = None
    accessibility_tags: list[str] = Field(default_factory=list)
    hard_excludes: list[str] = Field(default_factory=list)
