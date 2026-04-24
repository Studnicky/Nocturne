from __future__ import annotations

from pydantic import Field

from app.domain.requirement_draft import RequirementDraft
from app.domain.strict_model import StrictModel
from app.domain.visit_preferences import VisitPreferences


class RequirementExtraction(StrictModel):
    preferences: VisitPreferences = Field(default_factory=VisitPreferences)
    requirements: list[RequirementDraft] = Field(default_factory=list)
    missing_slots: list[str] = Field(default_factory=list)
