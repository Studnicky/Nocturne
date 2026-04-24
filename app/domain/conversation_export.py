from __future__ import annotations

from pydantic import Field

from app.domain.activity import Activity
from app.domain.agent_usage import AgentUsage
from app.domain.message import Message
from app.domain.requirement_entity import RequirementEntity
from app.domain.source_document import SourceDocument
from app.domain.strict_model import StrictModel
from app.domain.trip_state import TripState


JSONLD_CONTEXT: dict[str, str] = {
    "nocturne": "http://ontology.city-explorer.org/nocturne#",
    "prov": "http://www.w3.org/ns/prov#",
    "xsd": "http://www.w3.org/2001/XMLSchema#",
    "conversationId": "nocturne:conversationId",
    "exportedAt": "nocturne:exportedAt",
    "history": "nocturne:hasMessage",
    "state": "nocturne:hasTripState",
    "requirements": "nocturne:hasRequirement",
    "activities": "nocturne:hasActivity",
    "source_documents": "nocturne:hasSourceDocument",
    "usage": "nocturne:hasUsage",
}


class ConversationExport(StrictModel):
    context: dict[str, str] = Field(default_factory=lambda: dict(JSONLD_CONTEXT), alias="@context")
    type: str = Field(default="nocturne:ConversationExport", alias="@type")
    conversation_id: str = Field(alias="conversationId")
    exported_at: str = Field(alias="exportedAt")
    history: list[Message] = Field(default_factory=list)
    state: TripState = Field(default_factory=TripState)
    requirements: list[RequirementEntity] = Field(default_factory=list)
    activities: list[Activity] = Field(default_factory=list)
    source_documents: list[SourceDocument] = Field(default_factory=list)
    usage: list[AgentUsage] = Field(default_factory=list)

    model_config = {"populate_by_name": True, "extra": "ignore"}
