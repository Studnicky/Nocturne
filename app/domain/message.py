from typing import Literal

from app.domain.agent_role import AgentRole
from app.domain.strict_model import StrictModel


class Message(StrictModel):
    role: Literal["user", "assistant"]
    content: str
    agent: AgentRole | None = None
