from __future__ import annotations

from pydantic import Field

from app.domain.activity_draft import ActivityDraft
from app.domain.strict_model import StrictModel


class ActivityQualification(StrictModel):
    activities: list[ActivityDraft] = Field(default_factory=list)
