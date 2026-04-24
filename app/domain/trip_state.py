from __future__ import annotations

from pydantic import Field

from app.domain.handoff_state import HandoffState
from app.domain.proposal_set import ProposalSet
from app.domain.requirement_entity import RequirementEntity
from app.domain.retrieval_job import RetrievalJob
from app.domain.retrieval_plan import RetrievalPlan
from app.domain.strict_model import StrictModel
from app.domain.visit_preferences import VisitPreferences


class TripState(StrictModel):
    preferences: VisitPreferences = Field(default_factory=VisitPreferences)
    requirements: list[RequirementEntity] = Field(default_factory=list)
    handoff: HandoffState = Field(default_factory=HandoffState)
    retrieval_plan: RetrievalPlan | None = None
    retrieval_jobs: list[RetrievalJob] = Field(default_factory=list)
    sources_hit: list[str] = Field(default_factory=list)
    ingest_batch_id: str | None = None
    proposal_summary: ProposalSet | None = None
    validation_error: str | None = None
