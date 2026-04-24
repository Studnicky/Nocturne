"""Per-worker scouting subgraph.

One `Send` from the parent specialist_plan fires a compiled instance of this
subgraph per selected retrieval task. The pipeline inside is an explicit DAG
of small focused nodes — each one deterministic or LLM, nothing long-and-loopy:

    build_query  →  search  →  fetch  →  qualify  →  aggregate

Failures propagate as LLMInvocationError via the qualify step and are turned
into a FAILED RetrievalJob by aggregate, so the parent graph's fan-in sees a
typed result rather than a silent exception.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, TypedDict
from uuid import uuid4

from langgraph.graph import END, StateGraph

from app.domain.activity import Activity
from app.domain.agent_role import AgentRole
from app.domain.llm_error import LLMInvocationError
from app.domain.retrieval_job import RetrievalJob
from app.domain.retrieval_status import RetrievalStatus
from app.domain.source_document import SourceDocument
from app.domain.trip_state import TripState
from app.observability.activity_log import log_activity
from app.tools.geo_tool import GeoLookupResult
from app.tools.web_tool import WebSearchResult


if TYPE_CHECKING:
    from app.services.specialist import SpecialistService


def _append(current: list, new_values: list) -> list:
    return list(current) + list(new_values)


class WorkerState(TypedDict, total=False):
    worker_name: str
    worker_config: dict
    trip_state: TripState
    geo_result: GeoLookupResult
    conversation_id: str
    ingest_batch_id: str
    query: str
    search_results: Annotated[list[WebSearchResult], _append]
    source_documents: Annotated[list[SourceDocument], _append]
    qualified_activities: Annotated[list[Activity], _append]
    llm_error: LLMInvocationError | None
    retrieval_job: RetrievalJob | None


class ScoutGraph:
    """Wraps a compiled subgraph + the node implementations.

    Each method is intentionally small and does one thing — the subgraph edges
    make the flow visible rather than burying it inside a 60-line run_worker().
    """

    def __init__(self, service: "SpecialistService") -> None:
        self.service = service
        self.compiled = self._build()

    def _build(self):
        graph = StateGraph(WorkerState)
        graph.add_node("build_query", self.build_query)
        graph.add_node("search", self.search)
        graph.add_node("fetch", self.fetch)
        graph.add_node("qualify", self.qualify)
        graph.add_node("aggregate", self.aggregate)
        graph.set_entry_point("build_query")
        graph.add_edge("build_query", "search")
        graph.add_edge("search", "fetch")
        graph.add_edge("fetch", "qualify")
        graph.add_edge("qualify", "aggregate")
        graph.add_edge("aggregate", END)
        return graph.compile()

    def invoke(self, state: WorkerState) -> WorkerState:
        return self.compiled.invoke(state)

    # ----- nodes -----

    def build_query(self, state: WorkerState) -> dict:
        query = self.service.build_worker_query(
            worker_config=state["worker_config"],
            state=state["trip_state"],
            preferences=state["trip_state"].preferences,
            geo_result=state["geo_result"],
        )
        return {"query": query}

    def search(self, state: WorkerState) -> dict:
        with log_activity(
            activity_type=f"{state['worker_name']}.search",
            agent=state["worker_name"],
            component=f"SearchBackend({state['worker_config'].get('search_backend', 'ddg')})",
        ) as recorder:
            recorder.record_input(kind="query", value=state["query"])
            backend_name = str(state["worker_config"].get("search_backend", "ddg"))
            results = self.service.search_for_worker(
                worker_config=state["worker_config"],
                query=state["query"],
            )
            recorder.record_output(
                kind="search_results",
                payload={"backend": backend_name, "count": len(results), "urls": [r.url for r in results]},
            )
        return {"search_results": list(results)}

    def fetch(self, state: WorkerState) -> dict:
        documents: list[SourceDocument] = []
        for result in state["search_results"]:
            document = self.service.persist_source_document(
                result=result,
                query=state["query"],
                ingest_batch_id=state["ingest_batch_id"],
                conversation_id=state["conversation_id"],
                extractor_name=state["worker_name"],
            )
            documents.append(document)
        with log_activity(
            activity_type=f"{state['worker_name']}.fetch",
            agent=state["worker_name"],
            component="PageFetcher",
        ) as recorder:
            recorder.record_input(kind="urls", payload={"count": len(state["search_results"])})
            recorder.record_output(
                kind="source_documents",
                payload={"count": len(documents), "sources": [d.source_site for d in documents]},
            )
        return {"source_documents": documents}

    def qualify(self, state: WorkerState) -> dict:
        qualified: list[Activity] = []
        with log_activity(
            activity_type=f"{state['worker_name']}.qualify",
            agent=state["worker_name"],
            component="ActivityQualifier",
        ) as recorder:
            recorder.record_input(kind="source_documents", payload={"count": len(state["source_documents"])})
            try:
                for document in state["source_documents"]:
                    activities = self.service.qualify_source(
                        source_document=document,
                        preferences=state["trip_state"].preferences,
                        worker_category=str(state["worker_config"].get("category", "activity")),
                        conversation_id=state["conversation_id"],
                        ingest_batch_id=state["ingest_batch_id"],
                    )
                    qualified.extend(activities)
            except LLMInvocationError as error:
                recorder.annotate("llmErrorReason", error.reason.value)
                recorder.annotate("llmErrorDetail", error.detail[:300])
                return {"qualified_activities": qualified, "llm_error": error}
            recorder.record_output(kind="activities", payload={"count": len(qualified)})
        return {"qualified_activities": qualified}

    def aggregate(self, state: WorkerState) -> dict:
        worker = AgentRole(state["worker_name"])
        source_sites = list(state["worker_config"].get("source_sites", []))
        source_site = source_sites[0] if source_sites else "web"
        llm_error = state.get("llm_error")
        if llm_error is not None:
            job = RetrievalJob(
                worker=worker,
                source_site=source_site,
                query=state.get("query", ""),
                status=RetrievalStatus.FAILED,
                documents_ingested=len(state.get("source_documents", [])),
                activities_ingested=len(state.get("qualified_activities", [])),
                error=f"{llm_error.reason.value}: {llm_error.detail[:150]}",
            )
        elif not state.get("search_results"):
            job = RetrievalJob(
                worker=worker,
                source_site=source_site,
                query=state.get("query", ""),
                status=RetrievalStatus.FAILED,
                error="No results returned",
            )
        else:
            activities_count = len(state.get("qualified_activities", []))
            job = RetrievalJob(
                worker=worker,
                source_site=source_site,
                query=state.get("query", ""),
                status=RetrievalStatus.SUCCESS if activities_count else RetrievalStatus.FAILED,
                documents_ingested=len(state.get("source_documents", [])),
                activities_ingested=activities_count,
                error=None if activities_count else "No fully qualified activities produced",
            )
        return {"retrieval_job": job}
