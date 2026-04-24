from __future__ import annotations

import hashlib
from datetime import UTC, datetime
from uuid import uuid4

from app.database.manager import db
from app.domain.activity import Activity
from app.domain.agent_role import AgentRole
from app.domain.proposal_set import ProposalSet
from app.domain.requirement_relation import RequirementRelation
from app.domain.retrieval_job import RetrievalJob
from app.domain.retrieval_plan import RetrievalPlan
from app.domain.retrieval_status import RetrievalStatus
from app.domain.retrieval_task import RetrievalTask
from app.domain.source_document import SourceDocument
from app.domain.trip_state import TripState
from app.domain.visit_preferences import VisitPreferences
from app.services.activity_qualifier import ActivityQualifier
from app.services.rag import RAGService
from app.tools.geo_tool import GeoLookupResult, GeoLookupTool
from app.tools.page_fetcher import PageFetcher
from app.tools.search_backends import SearchBackend, backend_for
from app.tools.web_tool import WebSearchResult


class SpecialistService:
    """State-free entry points for the specialist pipeline.

    All multi-step work happens in the ScoutGraph subgraph — this class just
    exposes the small per-phase helpers the subgraph's nodes call.
    """

    def __init__(
        self,
        config: dict,
        *,
        rag_service: RAGService | None = None,
        geo_lookup_tool: GeoLookupTool | None = None,
        activity_qualifier: ActivityQualifier | None = None,
        page_fetcher: PageFetcher | None = None,
        search_backend_factory=backend_for,
    ) -> None:
        self.config = config
        runtime_config = config.get("runtime", {})
        self.tool_max_attempts = int(runtime_config.get("tool_max_attempts", 1))
        self.rag = rag_service or RAGService()
        self.geo_lookup_tool = geo_lookup_tool or GeoLookupTool(
            max_attempts=self.tool_max_attempts,
            timeout_seconds=float(runtime_config.get("tool_timeout_seconds", 10)),
        )
        self.activity_qualifier = activity_qualifier or ActivityQualifier(
            adapter=None,
            max_attempts=int(runtime_config.get("agent_max_attempts", 1)),
        )
        self.page_fetcher = page_fetcher or PageFetcher(
            timeout_seconds=float(runtime_config.get("page_fetch_timeout_seconds", 6)),
        )
        self._backend_factory = search_backend_factory

    # ----- specialist_plan node helpers -----

    def prepare(self, *, state: TripState, conversation_id: str) -> tuple[TripState, GeoLookupResult]:
        updated_state = state.model_copy(deep=True)
        updated_state.ingest_batch_id = str(uuid4())
        updated_state.retrieval_jobs = []
        updated_state.sources_hit = []
        updated_state.validation_error = None
        updated_state.retrieval_plan = None
        geo_result = self._geo_lookup_and_persist(
            preferences=updated_state.preferences,
            ingest_batch_id=updated_state.ingest_batch_id,
            conversation_id=conversation_id,
        )
        return updated_state, geo_result

    def build_plan(self, *, state: TripState) -> TripState:
        workers_config = self.config.get("workers", {}) or {}
        hard_excludes = {token.lower() for token in state.preferences.hard_excludes}
        for requirement in state.requirements:
            if requirement.relation == RequirementRelation.EXCLUDES:
                hard_excludes.add(requirement.normalized_value.lower())

        tasks: list[RetrievalTask] = []
        excluded: list[str] = []
        for worker_name, worker_config in workers_config.items():
            category = str(worker_config.get("category", "activity"))
            if category.lower() in hard_excludes or worker_name.lower() in hard_excludes:
                excluded.append(worker_name)
                continue
            tasks.append(
                RetrievalTask(
                    worker=AgentRole(worker_name),
                    category=category,
                    query_prefix=str(worker_config.get("query_prefix", "things to do")),
                    source_sites=list(worker_config.get("source_sites", [])),
                    max_results=int(worker_config.get("max_results", 3)),
                    selection_reason=_selection_reason(category, state.preferences),
                )
            )

        rationale = (
            f"Selected {len(tasks)} worker branch(es)"
            + (f"; excluded {', '.join(excluded)}" if excluded else "")
        )
        updated_state = state.model_copy(deep=True)
        updated_state.retrieval_plan = RetrievalPlan(
            tasks=tasks,
            excluded_workers=excluded,
            rationale=rationale,
        )
        return updated_state

    # ----- scout subgraph node helpers -----

    def build_worker_query(
        self,
        *,
        worker_config: dict,
        state: TripState,
        preferences: VisitPreferences,
        geo_result: GeoLookupResult,
    ) -> str:
        interests = " ".join(preferences.interests) if preferences.interests else "things to do"
        dayparts = " ".join(preferences.dayparts)
        visit_window = preferences.visit_window or ""
        target_area = preferences.city_or_area or geo_result.normalized_area
        requirement_terms = " ".join(
            requirement.normalized_value
            for requirement in state.requirements
            if requirement.relation in {RequirementRelation.REQUIRES, RequirementRelation.PREFERS}
        )
        excluded_terms = " ".join(
            f'-"{requirement.normalized_value}"'
            for requirement in state.requirements
            if requirement.relation == RequirementRelation.EXCLUDES
        )
        query_prefix = str(worker_config.get("query_prefix", "things to do"))
        return f"{query_prefix} {interests} {dayparts} in {target_area} {visit_window} {requirement_terms} {excluded_terms}".strip()

    def search_for_worker(
        self,
        *,
        worker_config: dict,
        query: str,
    ) -> list[WebSearchResult]:
        backend: SearchBackend = self._backend_factory(worker_config.get("search_backend"))
        sites = list(worker_config.get("source_sites", []))
        site = sites[0] if sites else None
        max_results = int(worker_config.get("max_results", 3))
        for _ in range(self.tool_max_attempts):
            try:
                return backend.search(query, site=site, max_results=max_results)
            except Exception:
                continue
        return []

    def persist_source_document(
        self,
        *,
        result: WebSearchResult,
        query: str,
        ingest_batch_id: str,
        conversation_id: str,
        extractor_name: str,
    ) -> SourceDocument:
        fetched_body = self.page_fetcher.fetch(result.url)
        raw_text = f"{result.title}\n{result.snippet}"
        if fetched_body:
            raw_text = f"{result.title}\n{result.snippet}\n\n--- page body ---\n{fetched_body}"
        content_hash = _hash_text(f"{result.url}|{raw_text}")
        if db.source_document_exists_by_hash(conversation_id=conversation_id, content_hash=content_hash):
            # Cross-batch dedup: this URL has already been ingested into this
            # conversation. Re-use the existing source_id so the qualifier can
            # still run against it without duplicating the page in the graph.
            return db.source_document_by_hash(conversation_id=conversation_id, content_hash=content_hash)
        document = SourceDocument(
            id=str(uuid4()),
            source_site=result.source_site,
            source_url=result.url,
            fetched_at=_utc_now_iso(),
            query_used=query,
            raw_text=raw_text,
            http_status=200,
            content_hash=content_hash,
            extractor_name=extractor_name,
            ingest_batch_id=ingest_batch_id,
            conversation_id=conversation_id,
        )
        db.save_source_document(document)
        return document

    def qualify_source(
        self,
        *,
        source_document: SourceDocument,
        preferences: VisitPreferences,
        worker_category: str,
        conversation_id: str,
        ingest_batch_id: str,
    ) -> list[Activity]:
        activities = self.activity_qualifier.qualify(
            source_document=source_document,
            preferences=preferences,
            worker_category=worker_category,
            conversation_id=conversation_id,
            ingest_batch_id=ingest_batch_id,
        )
        for activity in activities:
            db.save_activity(activity)
        return activities

    # ----- proposal_specialist (fan-in) node helper -----

    def finalize(self, *, state: TripState, worker_jobs: list[RetrievalJob]) -> tuple[TripState, str]:
        updated_state = state.model_copy(deep=True)
        updated_state.retrieval_jobs = list(worker_jobs)
        updated_state.sources_hit = sorted({job.source_site for job in worker_jobs if job.status == RetrievalStatus.SUCCESS})

        activities = self.rag.retrieve_activities_for_preferences(
            preferences=updated_state.preferences,
            ingest_batch_id=updated_state.ingest_batch_id or "",
        )
        ranked_activities = _rank_activities(updated_state.preferences, activities)

        if not ranked_activities:
            updated_state.proposal_summary = ProposalSet(
                title=f"Things to do in {updated_state.preferences.city_or_area or 'your destination'}",
                summary="I could not qualify any retrieved results against the event schema and hard requirements.",
                activities=[],
            )
            reason_summary = _summarize_scout_errors(worker_jobs)
            if reason_summary is not None:
                return updated_state, reason_summary
            return (
                updated_state,
                "I retrieved source material, but nothing qualified cleanly against the event schema and your hard requirements. "
                "Try clarifying the area, time window, or constraints.",
            )

        proposal_set = ProposalSet(
            title=f"Things to do in {updated_state.preferences.city_or_area}",
            summary=_build_summary(updated_state.preferences, ranked_activities),
            activities=ranked_activities[:5],
        )
        updated_state.proposal_summary = proposal_set
        return updated_state, _build_response_text(proposal_set)

    # ----- direct in-process entry point for tests -----

    def execute(self, state: TripState, conversation_id: str) -> tuple[TripState, str]:
        """Single-call path used by the in-process mocked-LLM test. The live
        orchestrator composes the same stages via LangGraph nodes instead."""
        from app.services.scout_subgraph import ScoutGraph, WorkerState

        prepared_state, geo_result = self.prepare(state=state, conversation_id=conversation_id)
        planned_state = self.build_plan(state=prepared_state)
        scout_graph = ScoutGraph(self)
        jobs: list[RetrievalJob] = []
        for task in (planned_state.retrieval_plan.tasks if planned_state.retrieval_plan else []):
            worker_state: WorkerState = {
                "worker_name": task.worker.value,
                "worker_config": self.config["workers"][task.worker.value],
                "trip_state": planned_state,
                "geo_result": geo_result,
                "conversation_id": conversation_id,
                "ingest_batch_id": planned_state.ingest_batch_id or "",
                "query": "",
                "search_results": [],
                "source_documents": [],
                "qualified_activities": [],
                "llm_error": None,
                "retrieval_job": None,
            }
            final_state = scout_graph.invoke(worker_state)
            job = final_state.get("retrieval_job")
            if job is not None:
                jobs.append(job)
        return self.finalize(state=planned_state, worker_jobs=jobs)

    # ----- private helpers -----

    def _geo_lookup_and_persist(
        self,
        *,
        preferences: VisitPreferences,
        ingest_batch_id: str,
        conversation_id: str,
    ) -> GeoLookupResult:
        if not preferences.city_or_area and not preferences.anchor_location:
            return GeoLookupResult(normalized_area="", display_name="", raw_query="", fallback_used=True)

        result = self.geo_lookup_tool.run(preferences)
        raw_text = f"display_name={result.display_name}; lat={result.lat}; lon={result.lon}; fallback={result.fallback_used}"
        db.save_source_document(
            SourceDocument(
                id=str(uuid4()),
                source_site="nominatim.openstreetmap.org",
                source_url="https://nominatim.openstreetmap.org/search",
                fetched_at=_utc_now_iso(),
                query_used=result.raw_query,
                raw_text=raw_text,
                http_status=None,
                content_hash=_hash_text(raw_text),
                extractor_name="maps_or_geo_scout",
                ingest_batch_id=ingest_batch_id,
                conversation_id=conversation_id,
            )
        )
        return result


# ----- module-level pure functions (no self required) -----


def _rank_activities(preferences: VisitPreferences, activities: list[Activity]) -> list[Activity]:
    return sorted(activities, key=lambda activity: _score_activity(preferences, activity), reverse=True)


def _score_activity(preferences: VisitPreferences, activity: Activity) -> float:
    score = 0.0
    score += 2.0 * len(set(tag.lower() for tag in preferences.interests) & set(tag.lower() for tag in activity.interest_tags))
    score += 1.0 * len(set(daypart.lower() for daypart in preferences.dayparts) & set(daypart.lower() for daypart in activity.dayparts))
    if (
        preferences.budget
        and preferences.budget.max_amount is not None
        and activity.estimated_cost_max is not None
        and activity.estimated_cost_max <= preferences.budget.max_amount
    ):
        score += 1.0
    if preferences.family_friendly and activity.family_friendly:
        score += 1.0
    if preferences.age is not None and preferences.age >= activity.age_min:
        score += 0.5
    return score


def _build_summary(preferences: VisitPreferences, activities: list[Activity]) -> str:
    top_titles = ", ".join(activity.canonical_title for activity in activities[:3])
    return (
        f"Qualified proposals for {preferences.city_or_area} during {preferences.visit_window}, "
        f"focused on {', '.join(preferences.interests)}. Top matches: {top_titles}."
    )


def _build_response_text(proposal_set: ProposalSet) -> str:
    lines = [proposal_set.summary]
    for activity in proposal_set.activities[:3]:
        if activity.estimated_cost_min is not None or activity.estimated_cost_max is not None:
            cost_range = f"{activity.estimated_cost_min}-{activity.estimated_cost_max} {activity.cost_currency}"
        else:
            cost_range = "unknown cost"
        lines.append(
            f"- {activity.canonical_title} [{activity.category}] in {activity.area} "
            f"(cost {cost_range}, age {activity.age_min}+)"
        )
    return "\n".join(lines)


def _summarize_scout_errors(worker_jobs: list[RetrievalJob]) -> str | None:
    """If every scout failed with the same structured reason, surface it to the
    user instead of the generic 'nothing qualified' fallback. Otherwise return
    None so the caller uses its default message."""
    failures = [job for job in worker_jobs if job.status != RetrievalStatus.SUCCESS and job.error]
    if not failures or len(failures) != len(worker_jobs):
        return None
    reasons = {job.error.split(":", 1)[0].strip() for job in failures if job.error}
    if len(reasons) != 1:
        return None
    reason = next(iter(reasons))
    if reason == "quota_exhausted":
        return (
            "All scouts hit the LLM provider's quota before any results could be qualified. "
            "Wait a minute and try again, or switch providers via PUT /settings."
        )
    if reason == "credit_exhausted":
        return (
            "The LLM provider reports no remaining credit, so none of the scouts could qualify their hits. "
            "Top up the account or switch providers via PUT /settings."
        )
    if reason == "auth_failed":
        return (
            "The LLM provider rejected the API key, so no scouts could qualify. "
            "Set a valid key via PUT /settings or the environment."
        )
    if reason == "model_not_found":
        return (
            "The configured model isn't available on this provider. Update agents_config.yaml "
            "or override at runtime via PUT /settings."
        )
    if reason == "No results returned":
        return None  # empty-search case is already handled by the generic fallback
    return None


def _selection_reason(category: str, preferences: VisitPreferences) -> str:
    interests = ", ".join(preferences.interests) if preferences.interests else "default city-visit coverage"
    return f"category={category} matches requested interests: {interests}"


def _hash_text(value: str) -> str:
    return hashlib.sha256(value.encode("utf-8")).hexdigest()


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()
