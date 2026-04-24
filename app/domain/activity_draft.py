from __future__ import annotations

from pydantic import Field

from app.domain.strict_model import StrictModel


class ActivityDraft(StrictModel):
    canonical_title: str
    description: str
    city: str
    area: str
    category: str
    date: str  # REQUIRED per the hard date-gate. Drafts without a date are rejected at qualification time.
    start_time: str | None = None
    end_time: str | None = None
    dayparts: list[str] = Field(default_factory=list)
    interest_tags: list[str] = Field(default_factory=list)
    estimated_cost_min: float | None = None
    estimated_cost_max: float | None = None
    cost_currency: str = "USD"
    age_min: int = 0
    alcohol_served: bool = False
    family_friendly: bool | None = None
    accessibility_tags: list[str] = Field(default_factory=list)
    indoor_outdoor: str | None = None
    lat: float | None = None
    lon: float | None = None
    rating: float | None = None
    popularity: float | None = None
    editorial_score: float | None = None
