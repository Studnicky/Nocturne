from __future__ import annotations

# TODO: the POST handler in app/api/conversations.py should migrate to accepting
# ConversationImport (below) instead of ConversationExport. The server ignores
# any client-supplied exportedAt on import and populates a fresh one on the
# ConversationExport reply.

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
    """OUTPUT DTO: response body for GET conversation export.

    `exported_at` is server-populated with the moment the export was built.
    """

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


class ConversationImport(StrictModel):
    """INPUT DTO: request body for POST conversation import.

    Drops server-owned `exported_at` from the required surface. Callers MAY
    still supply `exportedAt` for JSON-LD round-trip ergonomics (e.g. re-posting
    a previously exported document) but the server treats it as advisory and
    generates a fresh timestamp on the corresponding ConversationExport reply.
    """

    context: dict[str, str] = Field(default_factory=lambda: dict(JSONLD_CONTEXT), alias="@context")
    type: str = Field(default="nocturne:ConversationExport", alias="@type")
    conversation_id: str = Field(alias="conversationId")
    exported_at: str | None = Field(default=None, alias="exportedAt")
    history: list[Message] = Field(default_factory=list)
    state: TripState = Field(default_factory=TripState)
    requirements: list[RequirementEntity] = Field(default_factory=list)
    activities: list[Activity] = Field(default_factory=list)
    source_documents: list[SourceDocument] = Field(default_factory=list)
    usage: list[AgentUsage] = Field(default_factory=list)

    model_config = {"populate_by_name": True, "extra": "ignore"}
