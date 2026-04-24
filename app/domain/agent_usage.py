from app.domain.agent_role import AgentRole
from app.domain.strict_model import StrictModel


class AgentUsage(StrictModel):
    agent: AgentRole
    input_tokens: int = 0
    output_tokens: int = 0
