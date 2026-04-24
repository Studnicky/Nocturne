from __future__ import annotations

from datetime import date

from app.domain.strict_model import StrictModel


class DateRange(StrictModel):
    """Inclusive ``[start, end]`` span of calendar dates.

    Used to carry a parsed visit window through retrieval filters (see
    :class:`app.domain.activity_query_filters.ActivityQueryFilters`). Both ends
    are timezone-agnostic ``date`` values — no time-of-day semantics. Callers
    that need overlap logic against stored ``startDate``/``endDate`` triples
    compare ``start <= stored_end`` and ``end >= stored_start`` (see
    :meth:`app.database.activity_repository.ActivityRepository.query_activities`).
    """

    start: date
    end: date
