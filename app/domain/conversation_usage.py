from __future__ import annotations

from pydantic import Field

from app.domain.agent_usage import AgentUsage
from app.domain.strict_model import StrictModel


class ConversationUsage(StrictModel):
    conversation_id: str
    agents: list[AgentUsage] = Field(default_factory=list)
