"""Per-worker scouting subgraph.

One `Send` from the parent specialist_plan fires a compiled instance of this
subgraph per selected retrieval task. The pipeline inside is an explicit DAG
of small focused nodes — each one deterministic or LLM, nothing long-and-loopy:

    build_query  →  search  →  fetch  →  qualify  →  aggregate

Failures propagate as LLMInvocationError via the qualify step and are turned
into a FAILED RetrievalJob by aggregate, so the parent graph's fan-in sees a
typed result rather than a silent exception.

Parent composition (F.1 — subgraph-as-node with state-transform wrapper):
----------------------------------------------------------------------
The parent graph composes this subgraph via LangGraph's native
subgraph-as-node pattern. The parent's `AgentState` does NOT match the
subgraph's `WorkerState`: scout-specific channels like `search_results`,
`source_documents`, and `qualified_activities` are isolated per-worker and
would collide across parallel `Send` fan-outs if lifted into `AgentState`.

We therefore use approach (a) from the design note: a thin state-transform
wrapper (`scout_as_node` below) adapts `AgentState` → `WorkerState` on entry
and `WorkerState` → `AgentState` fragment on exit. The wrapper receives the
*compiled* subgraph, so LangGraph still sees a subgraph node (not an opaque
closure over a `.invoke()` call) and checkpoint/stream instrumentation can
traverse the boundary.

Approach (b) — unifying state schemas by promoting worker-only fields onto
`AgentState` — was considered and rejected: parallel `Send` fan-out across
N scouts would require bespoke reducers for every worker-local field to
avoid cross-scout write collisions, which is strictly more complexity than
a tiny translation wrapper.
"""
from __future__ import annotations

from typing import TYPE_CHECKING, Annotated, Any, Callable, TypedDict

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
    make the retrieval flow visible rather than burying it inside one long method.
    """

    def __init__(self, service: "SpecialistService") -> None:
        self.service = service
        self.compiled = self._build()

    def _build(self):
        """Wire the scout subgraph DAG and return the compiled LangGraph runnable."""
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
        """Run the compiled subgraph end-to-end for a single worker branch."""
        return self.compiled.invoke(state)

    # ----- nodes -----

    def build_query(self, state: WorkerState) -> dict:
        """Node: assemble the search query string for this worker."""
        query = self.service.build_worker_query(
            worker_config=state["worker_config"],
            state=state["trip_state"],
            preferences=state["trip_state"].preferences,
            geo_result=state["geo_result"],
        )
        return {"query": query}

    def search(self, state: WorkerState) -> dict:
        """Node: run the configured search backend and record PROV-O activity."""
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
        """Node: fetch each search-result URL and persist (or dedup) its SourceDocument."""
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
        """Node: run the LLM qualifier over each fetched SourceDocument, capturing
        any LLMInvocationError onto WorkerState for aggregate to turn into FAILED."""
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
        """Node: fold qualify output into a single typed RetrievalJob.

        F.8: aggregate distinguishes SUCCESS / PARTIAL / FAILED by counting
        which source_documents contributed at least one qualified activity.
        PARTIAL is surfaced when some-but-not-all sources qualified so the
        specialist fan-in can treat it as degraded-but-usable rather than a
        hard failure.

        Deferred: ``SpecialistService._summarize_scout_errors`` currently
        lumps every non-SUCCESS status into "failed" when summarising user-
        facing errors. Treating PARTIAL as degraded-but-usable there is a
        behavioural change and out of scope for a non-semantic pass.
        """
        worker = AgentRole(state["worker_name"])
        source_sites = list(state["worker_config"].get("source_sites", []))
        source_site = source_sites[0] if source_sites else "web"
        documents = list(state.get("source_documents", []))
        activities = list(state.get("qualified_activities", []))
        llm_error = state.get("llm_error")
        if llm_error is not None:
            job = RetrievalJob(
                worker=worker,
                source_site=source_site,
                query=state.get("query", ""),
                status=RetrievalStatus.FAILED,
                documents_ingested=len(documents),
                activities_ingested=len(activities),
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
            job = RetrievalJob(
                worker=worker,
                source_site=source_site,
                query=state.get("query", ""),
                **_status_fields(documents=documents, activities=activities),
            )
        return {"retrieval_job": job}


def _contributing_document_ids(activities: list[Activity]) -> set[str]:
    ids: set[str] = set()
    for activity in activities:
        for document_id in activity.source_document_ids:
            ids.add(document_id)
    return ids


def _status_fields(*, documents: list[SourceDocument], activities: list[Activity]) -> dict:
    """Classify aggregate outcome across contributing source documents.

    - FAILED: no activities produced at all.
    - SUCCESS: every source document produced at least one qualified activity.
    - PARTIAL: some-but-not-all source documents produced activities.
    """
    document_count = len(documents)
    activity_count = len(activities)
    if activity_count == 0:
        return {
            "status": RetrievalStatus.FAILED,
            "documents_ingested": document_count,
            "activities_ingested": 0,
            "error": "No fully qualified activities produced",
        }
    if document_count == 0:
        # Activities without traceable source documents: treat as SUCCESS since
        # the qualifier produced output, but there's nothing to partition over.
        return {
            "status": RetrievalStatus.SUCCESS,
            "documents_ingested": 0,
            "activities_ingested": activity_count,
            "error": None,
        }
    contributing_ids = _contributing_document_ids(activities)
    document_ids = {document.id for document in documents}
    qualified_document_count = len(contributing_ids & document_ids)
    # Activities whose source_document_ids point at documents outside this
    # batch (cross-batch dedup) still count as contribution evidence for the
    # qualifier-ran-successfully signal, but cannot bump the
    # qualified_document_count past the documents we actually handled.
    if qualified_document_count == 0 and contributing_ids:
        # qualifier produced activities but none link back to our documents;
        # fall back to treating it as SUCCESS rather than PARTIAL — there's
        # no gap to signal.
        return {
            "status": RetrievalStatus.SUCCESS,
            "documents_ingested": document_count,
            "activities_ingested": activity_count,
            "error": None,
        }
    if qualified_document_count >= document_count:
        return {
            "status": RetrievalStatus.SUCCESS,
            "documents_ingested": document_count,
            "activities_ingested": activity_count,
            "error": None,
        }
    return {
        "status": RetrievalStatus.PARTIAL,
        "documents_ingested": document_count,
        "activities_ingested": activity_count,
        "error": f"qualified {qualified_document_count} of {document_count} sources",
    }


def scout_as_node(
    *,
    worker_name: str,
    worker_config: dict,
    compiled_subgraph: Any,
) -> Callable[[dict], dict]:
    """Wrap a compiled ScoutGraph subgraph so it plugs into the parent graph
    as a native subgraph node (F.1, approach (a)).

    The returned callable takes the parent `AgentState` dict, translates it
    into a `WorkerState` payload, invokes the *compiled* subgraph (so
    LangGraph sees a real subgraph invocation — not a closure over
    `ScoutGraph.invoke`), and returns an `AgentState` fragment containing the
    single produced `RetrievalJob`.

    The parent graph wires this as:
        workflow.add_node(worker_name, scout_as_node(
            worker_name=worker_name,
            worker_config=config["workers"][worker_name],
            compiled_subgraph=ScoutGraph(specialist_service).compiled,
        ))
    """

    def run(state: dict) -> dict:
        trip_state: TripState = state["state"]
        geo_result: GeoLookupResult = state.get("geo_result") or GeoLookupResult(
            normalized_area="",
            display_name="",
            raw_query="",
            fallback_used=True,
        )
        worker_state: WorkerState = {
            "worker_name": worker_name,
            "worker_config": worker_config,
            "trip_state": trip_state,
            "geo_result": geo_result,
            "conversation_id": state["conversation_id"],
            "ingest_batch_id": trip_state.ingest_batch_id or "",
            "query": "",
            "search_results": [],
            "source_documents": [],
            "qualified_activities": [],
            "llm_error": None,
            "retrieval_job": None,
        }
        final_state = compiled_subgraph.invoke(worker_state)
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

    return run
