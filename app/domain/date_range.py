from __future__ import annotations

from datetime import date

from app.domain.strict_model import StrictModel


class DateRange(StrictModel):
    start: date
    end: date
