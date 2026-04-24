from __future__ import annotations

from pydantic import Field

from app.domain.agent_role import AgentRole
from app.domain.strict_model import StrictModel


class RetrievalTask(StrictModel):
    worker: AgentRole
    category: str
    query_prefix: str
    source_sites: list[str] = Field(default_factory=list)
    max_results: int = 3
    selection_reason: str
