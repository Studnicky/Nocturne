from __future__ import annotations

from pydantic import Field

from app.domain.date_range import DateRange
from app.domain.strict_model import StrictModel


class ActivityQueryFilters(StrictModel):
    """Parameter object for :meth:`ActivityRepository.query_activities`.

    Bundles every optional filter dimension into a single value so callers
    never juggle ten keyword args inline. The only mandatory field is
    ``ingest_batch_id``, which scopes the query to a single retrieval batch;
    every other field narrows within that scope.

    Field semantics:
      - ``city_or_area``: case-insensitive substring match against stored city.
      - ``visit_window``: free-text fallback matched against the raw ``:date``
        literal (used when ``parsed_visit_window`` is absent).
      - ``parsed_visit_window``: structured date span; triggers strict
        overlap filtering against ``:startDate`` / ``:endDate``.
      - ``budget_max_amount``: upper bound on ``:estimatedCostMax``.
      - ``age``: upper bound on ``:ageMin`` (minimum admission age).
      - ``dayparts`` / ``interests`` / ``accessibility_tags``: multi-valued
        tag matches with lowercased SPARQL ``IN`` sets.
      - ``family_friendly``: when True, requires the boolean flag set.
      - ``hard_excludes``: structural NOT-EXISTS across category / interest
        tag / accessibility tag.
    """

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
