from __future__ import annotations

from datetime import date

from pydantic import Field

from app.domain.strict_model import StrictModel


class Activity(StrictModel):
    id: str
    canonical_title: str
    description: str
    city: str
    area: str
    category: str
    date: str  # Human-readable fallback (e.g. "this weekend", "2026-04-26/2026-04-28"). Kept for response rendering.
    start_date: date | None = None  # Structured ISO start — SPARQL date-range gate uses this.
    end_date: date | None = None  # Structured ISO end — single-day events use start_date == end_date.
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
    distance_from_anchor_km: float | None = None
    source_id: str
    source_document_ids: list[str] = Field(default_factory=list)
    ingest_batch_id: str
    conversation_id: str
