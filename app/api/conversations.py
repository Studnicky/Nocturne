from __future__ import annotations

import uuid

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from langchain_core.messages import AIMessage, HumanMessage

import yaml

from app.core.config import settings
from app.core.readiness import format_http_detail, readiness_snapshot
from app.core.runtime_overrides import RuntimeOverrideStore
from app.database.manager import db
from app.domain.agent_role import AgentRole
from app.domain.conversation import Conversation
from app.domain.conversation_cost import AgentCost, ConversationCost
from app.domain.conversation_created import ConversationCreated
from app.domain.conversation_export import ConversationExport, ConversationImport
from app.domain.message import Message
from app.domain.model_pricing import resolve_pricing
from app.domain.user_message_request import UserMessageRequest
from app.observability.activity_log import ActivityLog, log_activity
from app.observability.request_context import RequestContext
from app.services import orchestrator_cache
from app.services.orchestrator import NocturneOrchestrator

router = APIRouter()


def get_orchestrator() -> NocturneOrchestrator:
    """FastAPI dependency — returns the cached orchestrator singleton.

    The compiled LangGraph is reused across requests; cache invalidation is
    driven by runtime-override changes via :mod:`app.services.orchestrator_cache`.
    """
    return orchestrator_cache.get()


@router.post("", response_model=ConversationCreated)
async def create_conversation() -> ConversationCreated:
    """Create a fresh conversation and return its server-assigned id."""
    conversation_id = str(uuid.uuid4())
    db.conversations.create_conversation(conversation_id)
    return ConversationCreated(id=conversation_id)


@router.post("/{conversation_id}/messages", response_model=Message)
async def send_message(
    conversation_id: str,
    user_message: UserMessageRequest,
    orchestrator: NocturneOrchestrator = Depends(get_orchestrator),
) -> Message:
    """Send a user turn; runs the LangGraph DAG and returns the assistant reply."""
    conversation = db.conversations.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    snapshot = readiness_snapshot()
    if not snapshot.is_ready:
        raise HTTPException(status_code=503, detail=format_http_detail(snapshot))

    inbound_message = Message(role="user", content=user_message.content)
    db.conversations.save_message(conversation_id, inbound_message)

    conversation = db.conversations.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    history = []
    for message in conversation.history:
        if message.role == "user":
            history.append(HumanMessage(content=message.content))
        else:
            history.append(AIMessage(content=message.content))

    request_id = RequestContext.current_request_id() or RequestContext.new_request_id()
    activity_log = ActivityLog(conversation_id=conversation_id, request_id=request_id)
    graph = orchestrator.graph
    with activity_log.bind(), log_activity(
        activity_type="conversation.turn",
        agent="system",
        component="conversations.send_message",
    ) as turn_recorder:
        turn_recorder.record_input(kind="user_message", value=user_message.content)
        turn_recorder.annotate("turnIndex", len(conversation.history))
        result = graph.invoke(
            {
                "messages": history,
                "state": conversation.state,
                "conversation_id": conversation_id,
                "response_agent": None,
                "geo_result": None,
                "worker_results": [],
            }
        )
        db.conversations.update_state(conversation_id, result["state"])
        assistant_message = Message(
            role="assistant",
            content=result["messages"][-1].content,
            agent=result.get("response_agent"),
        )
        db.conversations.save_message(conversation_id, assistant_message)
        turn_recorder.record_output(
            kind="assistant_message",
            payload={"agent": assistant_message.agent.value if assistant_message.agent else None, "content": assistant_message.content},
        )
    return assistant_message


@router.get("/{conversation_id}", response_model=Conversation)
async def get_conversation(conversation_id: str) -> Conversation:
    """Return full conversation history, current TripState, and per-message agent attribution."""
    conversation = db.conversations.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.get("/{conversation_id}/usage")
async def get_usage(conversation_id: str):
    """Return per-agent token totals (input/output) captured across the conversation."""
    usage = db.conversations.get_usage(conversation_id)
    if usage is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return usage


@router.get("/{conversation_id}/cost", response_model=ConversationCost)
async def get_cost(conversation_id: str) -> ConversationCost:
    """Return USD cost attribution per agent for this conversation.

    Pricing is computed from the current orchestrator config + runtime
    overrides — the *active* (provider, model) rate is applied to every prior
    token for that agent. Per-call routing history isn't persisted, so the
    numbers are demo-grade rather than exact billing truth. Unknown
    (provider, model) pairs fall back to a zero rate with a log warning.
    """
    usage = db.conversations.get_usage(conversation_id)
    if usage is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    with open(settings.config_path, "r") as config_file:
        config = yaml.safe_load(config_file)
    agents_config = config.get("agents", {}) or {}
    overrides = RuntimeOverrideStore.current()

    fallback_agent_key = "proposal_specialist"
    agent_costs: list[AgentCost] = []
    running_total = 0.0
    for agent_usage in usage.agents:
        agent_key = agent_usage.agent.value
        config_source_key = agent_key if agent_key in agents_config else fallback_agent_key
        agent_config = agents_config.get(config_source_key, {})
        override = overrides.agents.get(config_source_key)
        provider = (override.provider if override and override.provider else agent_config.get("provider"))
        model = (override.model if override and override.model else agent_config.get("model"))
        input_rate, output_rate = resolve_pricing(provider, model)
        input_cost = round(agent_usage.input_tokens * input_rate / 1_000_000, 6)
        output_cost = round(agent_usage.output_tokens * output_rate / 1_000_000, 6)
        total_cost = round(input_cost + output_cost, 6)
        running_total += total_cost
        agent_costs.append(
            AgentCost(
                agent=AgentRole(agent_key),
                input_tokens=agent_usage.input_tokens,
                output_tokens=agent_usage.output_tokens,
                input_cost_usd=input_cost,
                output_cost_usd=output_cost,
                total_cost_usd=total_cost,
            )
        )
    return ConversationCost(
        conversation_id=conversation_id,
        agents=agent_costs,
        total_cost_usd=round(running_total, 6),
        priced_at=datetime.now(UTC).isoformat(),
    )


def _build_conversation_export(conversation_id: str) -> ConversationExport:
    conversation = db.conversations.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    usage = db.conversations.get_usage(conversation_id)
    return ConversationExport(
        conversationId=conversation_id,
        exportedAt=datetime.now(UTC).isoformat(),
        history=list(conversation.history),
        state=conversation.state,
        requirements=db.requirements.requirements_for_conversation(conversation_id),
        activities=db.activities.activities_for_conversation(conversation_id),
        source_documents=db.sources.source_documents_for_conversation(conversation_id),
        usage=list(usage.agents) if usage else [],
    )


@router.get("/{conversation_id}/export.jsonld")
async def export_conversation(conversation_id: str) -> JSONResponse:
    """Export the conversation as a self-describing JSON-LD document (history, state, requirements, activities, sources, usage)."""
    export = _build_conversation_export(conversation_id)
    return JSONResponse(
        content=export.model_dump(mode="json", by_alias=True),
        media_type="application/ld+json",
        headers={
            "Content-Disposition": f'attachment; filename="nocturne-{conversation_id}.jsonld"',
        },
    )


@router.post("/{conversation_id}/export.jsonld")
async def import_conversation(conversation_id: str, payload: ConversationImport) -> JSONResponse:
    """Re-import a previously exported JSON-LD conversation document, replacing any existing state at this id."""
    if payload.conversation_id != conversation_id:
        raise HTTPException(status_code=400, detail="conversationId in payload must match URL path")

    db.conversations.wipe_conversation(conversation_id)
    db.conversations.create_conversation(conversation_id)
    db.conversations.update_state(conversation_id, payload.state)
    for message in payload.history:
        db.conversations.save_message(conversation_id, message)
    for requirement in payload.requirements:
        db.requirements.save_requirement_entity(requirement)
    for source_document in payload.source_documents:
        db.sources.save_source_document(source_document)
    for activity in payload.activities:
        db.activities.save_activity(activity)

    export = _build_conversation_export(conversation_id)
    return JSONResponse(
        content=export.model_dump(mode="json", by_alias=True),
        media_type="application/ld+json",
    )
