from __future__ import annotations

import uuid

from datetime import UTC, datetime

from fastapi import APIRouter, Depends, HTTPException
from fastapi.responses import JSONResponse
from langchain_core.messages import AIMessage, HumanMessage

from app.core.config import settings
from app.database.manager import db
from app.domain.conversation import Conversation
from app.domain.conversation_created import ConversationCreated
from app.domain.conversation_export import ConversationExport
from app.domain.message import Message
from app.domain.user_message_request import UserMessageRequest
from app.observability.activity_log import ActivityLog, log_activity
from app.observability.request_context import RequestContext
from app.services.orchestrator import NocturneOrchestrator

router = APIRouter()


def get_orchestrator() -> NocturneOrchestrator:
    return NocturneOrchestrator(settings.config_path)


@router.post("", response_model=ConversationCreated)
async def create_conversation() -> ConversationCreated:
    conversation_id = str(uuid.uuid4())
    db.create_conversation(conversation_id)
    return ConversationCreated(id=conversation_id)


@router.post("/{conversation_id}/messages", response_model=Message)
async def send_message(
    conversation_id: str,
    user_message: UserMessageRequest,
    orchestrator: NocturneOrchestrator = Depends(get_orchestrator),
) -> Message:
    conversation = db.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")

    inbound_message = Message(role="user", content=user_message.content)
    db.save_message(conversation_id, inbound_message)

    conversation = db.get_conversation(conversation_id)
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
    graph = orchestrator.build_graph()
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
        db.update_state(conversation_id, result["state"])
        assistant_message = Message(
            role="assistant",
            content=result["messages"][-1].content,
            agent=result.get("response_agent"),
        )
        db.save_message(conversation_id, assistant_message)
        turn_recorder.record_output(
            kind="assistant_message",
            payload={"agent": assistant_message.agent.value if assistant_message.agent else None, "content": assistant_message.content},
        )
    return assistant_message


@router.get("/{conversation_id}", response_model=Conversation)
async def get_conversation(conversation_id: str) -> Conversation:
    conversation = db.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return conversation


@router.get("/{conversation_id}/usage")
async def get_usage(conversation_id: str):
    usage = db.get_usage(conversation_id)
    if usage is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    return usage


def _build_conversation_export(conversation_id: str) -> ConversationExport:
    conversation = db.get_conversation(conversation_id)
    if conversation is None:
        raise HTTPException(status_code=404, detail="Conversation not found")
    usage = db.get_usage(conversation_id)
    return ConversationExport(
        conversationId=conversation_id,
        exportedAt=datetime.now(UTC).isoformat(),
        history=list(conversation.history),
        state=conversation.state,
        requirements=db.requirements_for_conversation(conversation_id),
        activities=db.activities_for_conversation(conversation_id),
        source_documents=db.source_documents_for_conversation(conversation_id),
        usage=list(usage.agents) if usage else [],
    )


@router.get("/{conversation_id}/export.jsonld")
async def export_conversation(conversation_id: str) -> JSONResponse:
    export = _build_conversation_export(conversation_id)
    return JSONResponse(
        content=export.model_dump(mode="json", by_alias=True),
        media_type="application/ld+json",
        headers={
            "Content-Disposition": f'attachment; filename="nocturne-{conversation_id}.jsonld"',
        },
    )


@router.post("/{conversation_id}/export.jsonld")
async def import_conversation(conversation_id: str, payload: ConversationExport) -> JSONResponse:
    if payload.conversation_id != conversation_id:
        raise HTTPException(status_code=400, detail="conversationId in payload must match URL path")

    db.wipe_conversation(conversation_id)
    db.create_conversation(conversation_id)
    db.update_state(conversation_id, payload.state)
    for message in payload.history:
        db.save_message(conversation_id, message)
    for requirement in payload.requirements:
        db.save_requirement_entity(requirement)
    for source_document in payload.source_documents:
        db.save_source_document(source_document)
    for activity in payload.activities:
        db.save_activity(activity)

    export = _build_conversation_export(conversation_id)
    return JSONResponse(
        content=export.model_dump(mode="json", by_alias=True),
        media_type="application/ld+json",
    )
