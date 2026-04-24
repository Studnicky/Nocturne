from __future__ import annotations

from pydantic import Field

from app.domain.agent_role import AgentRole
from app.domain.strict_model import StrictModel
from app.domain.visit_preferences import VisitPreferences


class HandoffState(StrictModel):
    ready: bool = False
    triggered_by: AgentRole | None = None
    missing_slots: list[str] = Field(default_factory=list)
    normalized_preferences: VisitPreferences | None = None
    specialist_brief: str | None = None
