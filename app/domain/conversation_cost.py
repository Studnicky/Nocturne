"""Per-agent USD cost attribution for a conversation.

Token totals come from :class:`ConversationUsage`; per-million-token rates come
from :func:`app.domain.model_pricing.resolve_pricing`. Cost amounts are rounded
to 6 decimal places so sub-cent demo numbers remain legible without drifting
further into float-noise territory.

Limitation: we apply the *current* (provider, model) rate to every prior token,
since per-call routing history isn't persisted. Acceptable for the demo; flagged
here so downstream cost reporting doesn't over-claim precision.
"""
from __future__ import annotations

from pydantic import Field

from app.domain.agent_role import AgentRole
from app.domain.strict_model import StrictModel


class AgentCost(StrictModel):
    agent: AgentRole
    input_tokens: int = 0
    output_tokens: int = 0
    input_cost_usd: float = 0.0
    output_cost_usd: float = 0.0
    total_cost_usd: float = 0.0


class ConversationCost(StrictModel):
    conversation_id: str
    agents: list[AgentCost] = Field(default_factory=list)
    total_cost_usd: float = 0.0
    priced_at: str
