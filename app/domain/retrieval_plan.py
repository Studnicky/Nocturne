from __future__ import annotations

from pydantic import Field

from app.domain.retrieval_task import RetrievalTask
from app.domain.strict_model import StrictModel


class RetrievalPlan(StrictModel):
    tasks: list[RetrievalTask] = Field(default_factory=list)
    excluded_workers: list[str] = Field(default_factory=list)
    rationale: str | None = None
