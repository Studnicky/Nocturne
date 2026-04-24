from __future__ import annotations

from pydantic import Field

from app.domain.budget_range import BudgetRange
from app.domain.date_range import DateRange
from app.domain.strict_model import StrictModel


class VisitPreferences(StrictModel):
    city_or_area: str | None = None
    visit_window: str | None = None
    parsed_visit_window: DateRange | None = None
    dayparts: list[str] = Field(default_factory=list)
    interests: list[str] = Field(default_factory=list)
    budget: BudgetRange | None = None
    party_type: str | None = None
    mobility_radius_km: int | None = None
    must_haves: list[str] = Field(default_factory=list)
    hard_excludes: list[str] = Field(default_factory=list)
    anchor_location: str | None = None
    age: int | None = None
    accessibility_tags: list[str] = Field(default_factory=list)
    family_friendly: bool | None = None
    indoor_outdoor_preference: str | None = None
    is_complete: bool = False
