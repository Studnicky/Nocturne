"""Unit tests for ScoutGraph.aggregate — the fan-in node that turns worker
state into a typed RetrievalJob."""
from __future__ import annotations

from typing import Any
from unittest.mock import MagicMock

import pytest

from app.domain.activity import Activity
from app.domain.agent_role import AgentRole
from app.domain.llm_error import LLMErrorReason, LLMInvocationError
from app.domain.retrieval_status import RetrievalStatus
from app.domain.source_document import SourceDocument
from app.services.scout_subgraph import ScoutGraph, WorkerState


_WORKER_NAME = "editorial_scout"
_SOURCE_SITE = "timeout.com"


def _worker_config() -> dict[str, Any]:
    return {
        "category": "activity",
        "source_sites": [_SOURCE_SITE],
        "search_backend": "ddg",
    }


def _source_document(doc_id: str) -> SourceDocument:
    return SourceDocument(
        id=doc_id,
        source_site=_SOURCE_SITE,
        source_url=f"https://{_SOURCE_SITE}/{doc_id}",
        fetched_at="2026-04-23T00:00:00Z",
        query_used="test-query",
        raw_text="stub-text",
        http_status=200,
        content_hash=f"hash-{doc_id}",
        extractor_name=_WORKER_NAME,
        ingest_batch_id="batch-1",
        conversation_id="conv-1",
    )


def _activity(activity_id: str, source_document_ids: list[str] | None = None) -> Activity:
    return Activity(
        id=activity_id,
        canonical_title=f"Activity {activity_id}",
        description="stub description",
        city="New York",
        area="Greenpoint",
        category="nightlife",
        date="2026-04-26",
        source_id=f"src-{activity_id}",
        source_document_ids=source_document_ids if source_document_ids is not None else [f"doc-{activity_id}"],
        ingest_batch_id="batch-1",
        conversation_id="conv-1",
    )


@pytest.fixture()
def scout_graph() -> ScoutGraph:
    return ScoutGraph(MagicMock())


def test_aggregate_marks_job_failed_on_llm_error(scout_graph: ScoutGraph) -> None:
    llm_error = LLMInvocationError(
        reason=LLMErrorReason.QUOTA_EXHAUSTED,
        provider="gemini",
        model="gemini-2.5-flash",
        detail="429 RESOURCE_EXHAUSTED quota",
        retry_after_seconds=34,
    )
    state: WorkerState = {
        "worker_name": _WORKER_NAME,
        "worker_config": _worker_config(),
        "query": "greenpoint jazz",
        "search_results": [],
        "source_documents": [_source_document("d1")],
        "qualified_activities": [],
        "llm_error": llm_error,
    }

    result = scout_graph.aggregate(state)

    job = result["retrieval_job"]
    assert job.status is RetrievalStatus.FAILED
    assert job.worker is AgentRole.EDITORIAL_SCOUT
    assert job.source_site == _SOURCE_SITE
    assert job.error is not None
    assert job.error.startswith("quota_exhausted:")


def test_aggregate_marks_job_failed_on_empty_search_results(scout_graph: ScoutGraph) -> None:
    state: WorkerState = {
        "worker_name": _WORKER_NAME,
        "worker_config": _worker_config(),
        "query": "greenpoint jazz",
        "search_results": [],
        "source_documents": [],
        "qualified_activities": [],
        "llm_error": None,
    }

    result = scout_graph.aggregate(state)

    job = result["retrieval_job"]
    assert job.status is RetrievalStatus.FAILED
    assert job.worker is AgentRole.EDITORIAL_SCOUT
    assert job.error == "No results returned"


def test_aggregate_marks_job_success_when_every_source_contributes(scout_graph: ScoutGraph) -> None:
    documents = [_source_document("d1"), _source_document("d2")]
    activities = [
        _activity("a1", source_document_ids=["d1"]),
        _activity("a2", source_document_ids=["d2"]),
        _activity("a3", source_document_ids=["d1"]),
    ]
    # Populate search_results with stand-ins so the empty-results branch is skipped;
    # aggregate only inspects `len(search_results)`.
    state: WorkerState = {
        "worker_name": _WORKER_NAME,
        "worker_config": _worker_config(),
        "query": "greenpoint jazz",
        "search_results": [object(), object()],  # type: ignore[list-item]
        "source_documents": documents,
        "qualified_activities": activities,
        "llm_error": None,
    }

    result = scout_graph.aggregate(state)

    job = result["retrieval_job"]
    assert job.status is RetrievalStatus.SUCCESS
    assert job.worker is AgentRole.EDITORIAL_SCOUT
    assert job.documents_ingested == 2
    assert job.activities_ingested == 3
    assert job.error is None


def test_aggregate_marks_job_partial_when_some_sources_qualify(scout_graph: ScoutGraph) -> None:
    # Three documents; only two produce qualified activities. The third
    # contributes no activity and therefore triggers PARTIAL.
    documents = [_source_document("d1"), _source_document("d2"), _source_document("d3")]
    activities = [
        _activity("a1", source_document_ids=["d1"]),
        _activity("a2", source_document_ids=["d2"]),
    ]
    state: WorkerState = {
        "worker_name": _WORKER_NAME,
        "worker_config": _worker_config(),
        "query": "greenpoint jazz",
        "search_results": [object(), object(), object()],  # type: ignore[list-item]
        "source_documents": documents,
        "qualified_activities": activities,
        "llm_error": None,
    }

    result = scout_graph.aggregate(state)

    job = result["retrieval_job"]
    assert job.status is RetrievalStatus.PARTIAL
    assert job.worker is AgentRole.EDITORIAL_SCOUT
    assert job.documents_ingested == 3
    assert job.activities_ingested == 2
    assert job.error == "qualified 2 of 3 sources"


def test_aggregate_marks_job_failed_when_no_activities_produced(scout_graph: ScoutGraph) -> None:
    documents = [_source_document("d1"), _source_document("d2")]
    state: WorkerState = {
        "worker_name": _WORKER_NAME,
        "worker_config": _worker_config(),
        "query": "greenpoint jazz",
        "search_results": [object(), object()],  # type: ignore[list-item]
        "source_documents": documents,
        "qualified_activities": [],
        "llm_error": None,
    }

    result = scout_graph.aggregate(state)

    job = result["retrieval_job"]
    assert job.status is RetrievalStatus.FAILED
    assert job.worker is AgentRole.EDITORIAL_SCOUT
    assert job.documents_ingested == 2
    assert job.activities_ingested == 0
    assert job.error == "No fully qualified activities produced"
