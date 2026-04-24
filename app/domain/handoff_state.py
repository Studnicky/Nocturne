from __future__ import annotations

from typing import Any

from pydantic import Field

from app.domain.agent_role import AgentRole
from app.domain.strict_model import StrictModel


class HandoffState(StrictModel):
    ready: bool = False
    triggered_by: AgentRole | None = None
    missing_slots: list[str] = Field(default_factory=list)
    normalized_preferences: dict[str, Any] = Field(default_factory=dict)
    specialist_brief: str | None = None
