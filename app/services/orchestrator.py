from __future__ import annotations

from typing import Annotated, TypedDict

import yaml
from langchain_core.messages import AIMessage, BaseMessage, HumanMessage
from langgraph.graph import END, StateGraph
from langgraph.types import Send

from app.core.adapters import LLMAdapterFactory
from app.database.manager import db
from app.domain.agent_role import AgentRole
from app.domain.llm_error import LLMInvocationError
from app.domain.retrieval_job import RetrievalJob
from app.domain.retrieval_status import RetrievalStatus
from app.domain.trip_state import TripState
from app.observability.activity_log import log_activity
from app.services.activity_qualifier import ActivityQualifier
from app.services.intake import IntakeService
from app.services.requirement_extractor import RequirementExtractor
from app.services.specialist import SpecialistService
from app.services.token_usage import record_agent_usage
from app.tools.geo_tool import GeoLookupResult


def merge_trip_state(_: TripState, new_state: TripState) -> TripState:
    return new_state


def merge_geo_result(current: GeoLookupResult | None, new_value: GeoLookupResult | None) -> GeoLookupResult | None:
    return new_value or current


def append_messages(current: list[BaseMessage], new_values: list[BaseMessage]) -> list[BaseMessage]:
    return list(current) + list(new_values)


def append_worker_results(current: list[RetrievalJob], new_values: list[RetrievalJob]) -> list[RetrievalJob]:
    return list(current) + list(new_values)


class AgentState(TypedDict):
    messages: Annotated[list[BaseMessage], append_messages]
    state: Annotated[TripState, merge_trip_state]
    conversation_id: str
    response_agent: AgentRole | None
    geo_result: Annotated[GeoLookupResult | None, merge_geo_result]
    worker_results: Annotated[list[RetrievalJob], append_worker_results]


def _child_payload(state: AgentState) -> dict:
    payload: dict = {key: state[key] for key in AgentState.__annotations__}
    payload["messages"] = []
    payload["worker_results"] = []
    return payload


class NocturneOrchestrator:
    def __init__(self, config_path: str) -> None:
        with open(config_path, "r") as config_file:
            self.config = yaml.safe_load(config_file)
        runtime_config = self.config.get("runtime", {})

        intake_adapter = self._build_adapter("concierge_intake", self.config["agents"]["concierge_intake"])
        specialist_adapter = self._build_adapter("proposal_specialist", self.config["agents"]["proposal_specialist"])

        requirement_extractor = RequirementExtractor(
            adapter=intake_adapter,
            required_slots=list(self.config.get("preference_schema", {}).get("required_slots", [])),
            max_attempts=int(runtime_config.get("agent_max_attempts", 1)),
        )
        activity_qualifier = ActivityQualifier(
            adapter=specialist_adapter,
            max_attempts=int(runtime_config.get("agent_max_attempts", 1)),
        )

        self.intake_service = IntakeService(self.config, requirement_extractor)
        self.specialist_service = SpecialistService(
            self.config,
            activity_qualifier=activity_qualifier,
        )

    def intake_node(self, state: AgentState) -> AgentState:
        last_user_message = _latest_user_message(state["messages"])
        with log_activity(
            activity_type="intake.apply_user_message",
            agent=AgentRole.CONCIERGE_INTAKE.value,
            component="IntakeService",
        ) as recorder:
            recorder.record_input(kind="user_message", value=last_user_message)
            try:
                updated_state, response_text = self.intake_service.apply_user_message(
                    conversation_id=state["conversation_id"],
                    state=state["state"],
                    user_message=last_user_message,
                )
            except LLMInvocationError as error:
                recorder.annotate("llmErrorReason", error.reason.value)
                recorder.annotate("llmErrorDetail", error.detail[:300])
                if error.retry_after_seconds is not None:
                    recorder.annotate("retryAfterSeconds", error.retry_after_seconds)
                degraded_state = state["state"].model_copy(deep=True)
                degraded_state.validation_error = f"{error.reason.value}: {error.detail[:200]}"
                response_text = error.user_facing_message()
                recorder.record_output(kind="llm_error", value=response_text)
                return {
                    "messages": [AIMessage(content=response_text)],
                    "state": degraded_state,
                    "conversation_id": state["conversation_id"],
                    "response_agent": AgentRole.CONCIERGE_INTAKE,
                }
            self._persist_new_requirements(previous_state=state["state"], updated_state=updated_state)
            record_agent_usage(
                conversation_id=state["conversation_id"],
                agent=AgentRole.CONCIERGE_INTAKE,
                input_text=last_user_message,
                output_text=response_text,
                response_metadata=getattr(self.intake_service.requirement_extractor, "last_response_metadata", {}) or {},
            )
            recorder.record_output(kind="assistant_response", value=response_text)
            recorder.annotate("handoffReady", updated_state.handoff.ready)
            recorder.annotate("missingSlots", list(updated_state.handoff.missing_slots))
            recorder.annotate("requirementsCount", len(updated_state.requirements))
        return {
            "messages": [AIMessage(content=response_text)],
            "state": updated_state,
            "conversation_id": state["conversation_id"],
            "response_agent": AgentRole.CONCIERGE_INTAKE,
        }

    def specialist_node(self, state: AgentState) -> AgentState:
        with log_activity(
            activity_type="specialist.finalize",
            agent=AgentRole.PROPOSAL_SPECIALIST.value,
            component="SpecialistService",
        ) as recorder:
            recorder.record_input(
                kind="worker_jobs",
                payload={
                    "count": len(state["worker_results"]),
                    "workers": [job.worker.value for job in state["worker_results"]],
                },
            )
            updated_state, response_text = self.specialist_service.finalize(
                state=state["state"],
                worker_jobs=state["worker_results"],
            )
            record_agent_usage(
                conversation_id=state["conversation_id"],
                agent=AgentRole.PROPOSAL_SPECIALIST,
                input_text=updated_state.handoff.specialist_brief or "",
                output_text=response_text,
                response_metadata=getattr(self.specialist_service.activity_qualifier, "last_response_metadata", {}) or {},
            )
            proposals = updated_state.proposal_summary.activities if updated_state.proposal_summary else []
            recorder.record_output(
                kind="proposal_set",
                payload={
                    "title": updated_state.proposal_summary.title if updated_state.proposal_summary else "",
                    "activityCount": len(proposals),
                    "activities": [activity.canonical_title for activity in proposals],
                },
            )
            recorder.annotate("sourcesHit", list(updated_state.sources_hit))
        return {
            "messages": [AIMessage(content=response_text)],
            "state": updated_state,
            "conversation_id": state["conversation_id"],
            "response_agent": AgentRole.PROPOSAL_SPECIALIST,
            "geo_result": state["geo_result"],
            "worker_results": state["worker_results"],
        }

    def specialist_plan_node(self, state: AgentState) -> AgentState:
        with log_activity(
            activity_type="specialist.plan",
            agent=AgentRole.PROPOSAL_SPECIALIST.value,
            component="SpecialistService",
        ) as recorder:
            recorder.record_input(
                kind="handoff_state",
                payload={"ready": state["state"].handoff.ready, "missingSlots": state["state"].handoff.missing_slots},
            )
            prepared_state, geo_result = self.specialist_service.prepare(
                state=state["state"],
                conversation_id=state["conversation_id"],
            )
            planned_state = self.specialist_service.build_plan(state=prepared_state)
            plan = planned_state.retrieval_plan
            recorder.record_output(
                kind="retrieval_plan",
                payload={
                    "tasks": [task.worker.value for task in (plan.tasks if plan else [])],
                    "excludedWorkers": list(plan.excluded_workers) if plan else [],
                    "rationale": plan.rationale if plan else None,
                },
            )
            recorder.annotate("ingestBatchId", planned_state.ingest_batch_id)
        return {
            "messages": [],
            "state": planned_state,
            "conversation_id": state["conversation_id"],
            "response_agent": None,
            "geo_result": geo_result,
            "worker_results": [],
        }

    def route_after_intake(self, state: AgentState) -> str:
        if state["state"].handoff.ready:
            return "specialist_plan"
        return END

    def dispatch_workers(self, state: AgentState) -> list[Send]:
        plan = state["state"].retrieval_plan
        if plan is None or not plan.tasks:
            return [Send("proposal_specialist", _child_payload(state))]
        return [Send(task.worker.value, _child_payload(state)) for task in plan.tasks]

    def build_graph(self):
        workflow = StateGraph(AgentState)
        workflow.add_node("concierge_intake", self.intake_node)
        workflow.add_node("specialist_plan", self.specialist_plan_node)
        workflow.add_node("proposal_specialist", self.specialist_node)
        workflow.set_entry_point("concierge_intake")
        workflow.add_conditional_edges(
            "concierge_intake",
            self.route_after_intake,
            {"specialist_plan": "specialist_plan", END: END},
        )
        worker_names = list(self.config.get("workers", {}).keys())
        for worker_name in worker_names:
            workflow.add_node(worker_name, self._make_worker_node(worker_name))
            workflow.add_edge(worker_name, "proposal_specialist")
        workflow.add_conditional_edges(
            "specialist_plan",
            self.dispatch_workers,
            [*worker_names, "proposal_specialist"],
        )
        workflow.add_edge("proposal_specialist", END)
        return workflow.compile()

    def _build_adapter(self, agent_name: str, agent_config: dict):
        from app.core.runtime_overrides import RuntimeOverrideStore

        override = RuntimeOverrideStore.current().agents.get(agent_name)
        provider = (override.provider if override and override.provider else agent_config.get("provider"))
        model = (override.model if override and override.model else agent_config.get("model"))
        try:
            return LLMAdapterFactory.get_adapter(provider=provider, model=model)
        except Exception:
            return None

    def _persist_new_requirements(self, *, previous_state: TripState, updated_state: TripState) -> None:
        previous_ids = {requirement.id for requirement in previous_state.requirements}
        for requirement in updated_state.requirements:
            if requirement.id in previous_ids:
                continue
            db.save_requirement_entity(requirement)

    def _make_worker_node(self, worker_name: str):
        from app.services.scout_subgraph import ScoutGraph, WorkerState

        scout_graph = ScoutGraph(self.specialist_service)

        def worker_node(state: AgentState) -> dict:
            worker_config = self.config["workers"][worker_name]
            worker_state: WorkerState = {
                "worker_name": worker_name,
                "worker_config": worker_config,
                "trip_state": state["state"],
                "geo_result": state["geo_result"] or GeoLookupResult(
                    normalized_area="", display_name="", raw_query="", fallback_used=True,
                ),
                "conversation_id": state["conversation_id"],
                "ingest_batch_id": state["state"].ingest_batch_id or "",
                "query": "",
                "search_results": [],
                "source_documents": [],
                "qualified_activities": [],
                "llm_error": None,
                "retrieval_job": None,
            }
            final_state = scout_graph.invoke(worker_state)
            job = final_state.get("retrieval_job")
            if job is None:
                job = RetrievalJob(
                    worker=AgentRole(worker_name),
                    source_site=(worker_config.get("source_sites") or ["web"])[0],
                    query=final_state.get("query", ""),
                    status=RetrievalStatus.FAILED,
                    error="scout subgraph returned no job",
                )
            return {"worker_results": [job]}

        return worker_node


def _latest_user_message(messages: list[BaseMessage]) -> str:
    for message in reversed(messages):
        if isinstance(message, HumanMessage):
            content = message.content
            if isinstance(content, str):
                return content
    return ""
