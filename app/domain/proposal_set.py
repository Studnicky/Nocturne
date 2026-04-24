from __future__ import annotations

from pydantic import Field

from app.domain.activity import Activity
from app.domain.strict_model import StrictModel


class ProposalSet(StrictModel):
    title: str
    summary: str
    activities: list[Activity] = Field(default_factory=list)
