"""End-to-end progressive-intake + handoff + refinement scenario (hermetic).

Replicates the README's "Sample end-to-end interaction": six progressive
intake turns that reveal one slot at a time, a seventh turn that dispatches
the specialist after all required slots are populated, and two refinement
turns that re-enter intake, merge a new constraint, and re-run the
specialist pipeline with a fresh ``ingest_batch_id``.

All LLM calls are served by primed :class:`StubChatModel` queues; all web
retrieval is served by a :class:`StubSearchBackend` factory; all page fetch
calls are served by :class:`StubPageFetcher`. No network, no live provider.

The test drives the real FastAPI surface via :class:`fastapi.testclient.TestClient`
so the LangGraph DAG, PROV-O log pipe, and persistence layer are all
exercised — only the stochastic LLM/HTTP boundaries are stubbed.
"""
from __future__ import annotations

from datetime import date as _date
from typing import Any

import pytest
from fastapi.testclient import TestClient

from app.api.conversations import get_orchestrator
from app.core.config import settings
from app.domain.activity_draft import ActivityDraft
from app.domain.activity_qualification import ActivityQualification
from app.domain.budget_range import BudgetRange
from app.domain.requirement_draft import RequirementDraft
from app.domain.requirement_extraction import RequirementExtraction
from app.domain.requirement_relation import RequirementRelation
from app.domain.visit_preferences import VisitPreferences
from app.main import app
from app.services import orchestrator_cache
from app.services.orchestrator import NocturneOrchestrator
from app.tools.web_tool import WebSearchResult

from tests.fixtures.stub_chat_model import StubChatModel
from tests.fixtures.stub_page_fetcher import StubPageFetcher
from tests.fixtures.stub_search_backend import StubSearchBackend


# ---------------------------------------------------------------------------
# Canned LLM payloads — one per intake turn, plus the qualification batch.
# ---------------------------------------------------------------------------


def _turn1_extraction() -> RequirementExtraction:
    return RequirementExtraction(
        preferences=VisitPreferences(
            city_or_area="SoHo",
            visit_window="this weekend",
        ),
        requirements=[
            RequirementDraft(
                requirement_type="city_or_area",
                relation=RequirementRelation.REQUIRES,
                label="Target area",
                normalized_value="SoHo",
                source_text="visiting SoHo this weekend",
            )
        ],
    )


def _turn2_extraction() -> RequirementExtraction:
    return RequirementExtraction(
        preferences=VisitPreferences(dayparts=["evening"]),
    )


def _turn3_extraction() -> RequirementExtraction:
    return RequirementExtraction(
        preferences=VisitPreferences(interests=["art", "food"]),
    )


def _turn4_extraction() -> RequirementExtraction:
    return RequirementExtraction(
        preferences=VisitPreferences(
            budget=BudgetRange(min_amount=25, max_amount=75, currency="USD"),
        ),
    )


def _turn5_extraction() -> RequirementExtraction:
    return RequirementExtraction(preferences=VisitPreferences(age=32))


def _turn6_extraction() -> RequirementExtraction:
    return RequirementExtraction(preferences=VisitPreferences(party_type="couple"))


def _noop_extraction() -> RequirementExtraction:
    """Turn 7: user just says 'Give me the plan' — no new preferences to extract.

    Intake still runs on every turn (the graph is rooted at concierge_intake),
    so the stub queue must be primed even when no new slot information is
    present. Empty preferences merged onto the existing TripState is a no-op.
    """
    return RequirementExtraction(preferences=VisitPreferences())


def _turn8_refinement_extraction() -> RequirementExtraction:
    """Turn 8 refinement: tighten the budget cap from $75 to $50."""
    return RequirementExtraction(
        preferences=VisitPreferences(
            budget=BudgetRange(min_amount=25, max_amount=50, currency="USD"),
        ),
    )


def _turn9_refinement_extraction() -> RequirementExtraction:
    """Turn 9 refinement: swap galleries out for live music."""
    return RequirementExtraction(
        preferences=VisitPreferences(interests=["music", "food"]),
        requirements=[
            RequirementDraft(
                requirement_type="interest",
                relation=RequirementRelation.EXCLUDES,
                label="Drop galleries",
                normalized_value="galleries",
                source_text="drop the galleries",
            ),
        ],
    )


def _qualification_batch() -> ActivityQualification:
    """Two qualified ActivityDrafts per source — one age-restricted, one not."""
    return ActivityQualification(
        activities=[
            ActivityDraft(
                canonical_title="SoHo Contemporary Art Exhibition",
                description="An evening gallery crawl in SoHo.",
                city="SoHo",
                area="SoHo",
                category="editorial",
                date="this weekend",
                start_date=_date(2026, 4, 25),
                end_date=_date(2026, 4, 26),
                dayparts=["evening"],
                interest_tags=["art"],
                estimated_cost_min=20,
                estimated_cost_max=40,
                cost_currency="USD",
                age_min=0,
                alcohol_served=False,
                family_friendly=True,
            ),
            ActivityDraft(
                canonical_title="SoHo Tasting Menu Night",
                description="Six-course evening tasting menu in SoHo with pairings.",
                city="SoHo",
                area="SoHo",
                category="venue",
                date="this weekend",
                start_date=_date(2026, 4, 25),
                end_date=_date(2026, 4, 26),
                dayparts=["evening"],
                interest_tags=["food"],
                estimated_cost_min=45,
                estimated_cost_max=65,
                cost_currency="USD",
                age_min=21,
                alcohol_served=True,
                family_friendly=False,
            ),
        ]
    )


# ---------------------------------------------------------------------------
# Orchestrator assembly — real NocturneOrchestrator wired with stub adapters.
# ---------------------------------------------------------------------------


class _StubOrchestratorHarness:
    """Owns the orchestrator + its two StubChatModels + stub retrieval layer.

    Constructed once per test; priming helpers append onto the per-schema FIFO
    queues on the stub chat models before each POST /messages call.
    """

    def __init__(self) -> None:
        self.intake_stub = StubChatModel()
        self.qualifier_stub = StubChatModel()
        orchestrator = NocturneOrchestrator(settings.config_path)
        orchestrator.intake_service.requirement_extractor.adapter = self.intake_stub
        orchestrator.specialist_service.activity_qualifier.adapter = self.qualifier_stub
        orchestrator.specialist_service.page_fetcher = StubPageFetcher(
            default_body="A curated SoHo evening experience in an accessible venue.",
        )
        orchestrator.specialist_service._backend_factory = _per_worker_backend_factory
        self.orchestrator = orchestrator

    def prime_intake(self, extraction: RequirementExtraction) -> None:
        self.intake_stub.set_structured_response(RequirementExtraction, extraction)

    def prime_specialist_plan(self, qualification: ActivityQualification, scout_count: int = 5) -> None:
        """Prime one qualification payload per scout-sourced document.

        The running config declares five scouts; each scout fetches one unique
        URL (see :func:`_per_worker_backend_factory`) → one SourceDocument →
        one qualify call. Priming N copies keeps the FIFO queue aligned with
        the DAG's fan-out.
        """
        for _ in range(scout_count):
            self.qualifier_stub.set_structured_response(ActivityQualification, qualification)


# Per-worker backend — a fresh StubSearchBackend whose single WebSearchResult
# has a worker-unique URL so cross-scout dedup doesn't collapse documents.
_WORKER_STUB_RESULTS: dict[str, list[WebSearchResult]] = {
    "ddg": [
        WebSearchResult(
            title="SoHo weekend picks — DDG",
            snippet="Evening art + food picks in SoHo this weekend.",
            url="https://timeout.com/soho-weekend-picks",
            source_site="timeout.com",
        ),
        WebSearchResult(
            title="SoHo gallery crawl",
            snippet="Saturday gallery crawl guide.",
            url="https://eventbrite.com/soho-gallery-crawl",
            source_site="eventbrite.com",
        ),
        WebSearchResult(
            title="SoHo tasting menus",
            snippet="Top tasting-menu spots in SoHo.",
            url="https://tripadvisor.com/soho-tasting-menus",
            source_site="tripadvisor.com",
        ),
    ],
    "anthropic": [
        WebSearchResult(
            title="SoHo open-web picks (Claude)",
            snippet="Curated SoHo evening picks.",
            url="https://example.com/soho-open-web-anthropic",
            source_site="example.com",
        ),
    ],
    "gemini": [
        WebSearchResult(
            title="SoHo open-web picks (Gemini)",
            snippet="Grounded SoHo evening picks.",
            url="https://example.com/soho-open-web-gemini",
            source_site="example.com",
        ),
    ],
}


_BACKEND_CALL_INDEX: dict[str, int] = {"ddg": 0}


def _per_worker_backend_factory(backend_name: str | None) -> StubSearchBackend:
    """Return a StubSearchBackend whose first result is worker-unique.

    The three DDG scouts share the ``ddg`` backend string, so we rotate the
    worker-unique URL by call index on each factory invocation. Anthropic and
    Gemini each have their own backend string and a single preloaded result.
    """
    key = (backend_name or "ddg").lower()
    if key in {"anthropic", "gemini"}:
        return StubSearchBackend(list(_WORKER_STUB_RESULTS[key]))
    # DDG: pick the next worker-unique URL in the rotation.
    pool = _WORKER_STUB_RESULTS["ddg"]
    index = _BACKEND_CALL_INDEX["ddg"] % len(pool)
    _BACKEND_CALL_INDEX["ddg"] += 1
    return StubSearchBackend([pool[index]])


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


@pytest.fixture
def harness() -> _StubOrchestratorHarness:
    _BACKEND_CALL_INDEX["ddg"] = 0
    orchestrator_cache.invalidate()
    return _StubOrchestratorHarness()


@pytest.fixture
def client(harness: _StubOrchestratorHarness) -> Any:
    """FastAPI TestClient with :func:`get_orchestrator` overridden to return
    the pre-wired stub-backed orchestrator so every request uses the same
    primed stub queues."""
    app.dependency_overrides[get_orchestrator] = lambda: harness.orchestrator
    with TestClient(app) as test_client:
        yield test_client
    app.dependency_overrides.pop(get_orchestrator, None)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _primed_turn(
    client: Any,
    harness: _StubOrchestratorHarness,
    conversation_id: str,
    message: str,
    *,
    extraction: RequirementExtraction | None = None,
    qualification: ActivityQualification | None = None,
    scout_count: int = 5,
) -> dict:
    """Prime the stub queues, POST the user message, return the response body."""
    if extraction is not None:
        harness.prime_intake(extraction)
    if qualification is not None:
        harness.prime_specialist_plan(qualification, scout_count=scout_count)
    response = client.post(
        f"/conversations/{conversation_id}/messages",
        json={"content": message},
    )
    assert response.status_code == 200, response.text
    return response.json()


# ---------------------------------------------------------------------------
# The scenario
# ---------------------------------------------------------------------------


def test_progressive_intake_completes_handoff_and_allows_refinement(
    client: TestClient, harness: _StubOrchestratorHarness
) -> None:
    # -- Conversation creation ------------------------------------------------
    created = client.post("/conversations")
    assert created.status_code == 200
    conversation_id = created.json()["id"]

    # -- Turn 1: vague opener -------------------------------------------------
    reply1 = _primed_turn(
        client,
        harness,
        conversation_id,
        "I'm visiting SoHo this weekend.",
        extraction=_turn1_extraction(),
    )
    assert reply1["agent"] == "concierge_intake"
    content1_lower = reply1["content"].lower()
    assert "times of day" in content1_lower or "dayparts" in content1_lower

    # -- Turn 2: dayparts -----------------------------------------------------
    reply2 = _primed_turn(
        client,
        harness,
        conversation_id,
        "Evenings.",
        extraction=_turn2_extraction(),
    )
    assert reply2["agent"] == "concierge_intake"
    content2_lower = reply2["content"].lower()
    assert "kinds of things" in content2_lower or "interests" in content2_lower

    # -- Turn 3: interests ----------------------------------------------------
    reply3 = _primed_turn(
        client,
        harness,
        conversation_id,
        "Art galleries and food.",
        extraction=_turn3_extraction(),
    )
    assert reply3["agent"] == "concierge_intake"
    assert "budget" in reply3["content"].lower()

    # -- Turn 4: budget -------------------------------------------------------
    reply4 = _primed_turn(
        client,
        harness,
        conversation_id,
        "$25 to $75 per person.",
        extraction=_turn4_extraction(),
    )
    assert reply4["agent"] == "concierge_intake"
    assert "age" in reply4["content"].lower()

    # -- Turn 5: age ----------------------------------------------------------
    reply5 = _primed_turn(
        client,
        harness,
        conversation_id,
        "I'm 32.",
        extraction=_turn5_extraction(),
    )
    assert reply5["agent"] == "concierge_intake"
    content5_lower = reply5["content"].lower()
    assert "travelling with" in content5_lower or "party" in content5_lower

    # -- Turn 6: party type — handoff flips + specialist dispatches ----------
    # The LangGraph router is unconditional: as soon as intake sets
    # ``handoff.ready=True`` during turn 6, ``route_after_intake`` forwards
    # execution onto ``specialist_plan`` → scouts → ``proposal_specialist``
    # within the same turn. The final reply is therefore authored by the
    # specialist even though the intake node also produced an "I have enough
    # to hand this off..." message earlier in the same DAG pass (that message
    # lives on ``result["messages"]`` but is not the last one, so it does
    # not become the persisted assistant_message). We prime the qualifier
    # queues so the auto-dispatched specialist run has fixtures to consume.
    reply6 = _primed_turn(
        client,
        harness,
        conversation_id,
        "My partner.",
        extraction=_turn6_extraction(),
        qualification=_qualification_batch(),
    )
    assert reply6["agent"] == "proposal_specialist"

    # Snapshot the state: handoff ready, no missing slots, all 7 populated.
    state_after_intake = client.get(f"/conversations/{conversation_id}").json()["state"]
    assert state_after_intake["handoff"]["ready"] is True
    assert state_after_intake["handoff"]["missing_slots"] == []
    prefs_after_intake = state_after_intake["preferences"]
    assert prefs_after_intake["city_or_area"] == "SoHo"
    assert prefs_after_intake["visit_window"] == "this weekend"
    assert prefs_after_intake["dayparts"] == ["evening"]
    assert set(prefs_after_intake["interests"]) == {"art", "food"}
    assert prefs_after_intake["budget"] == {
        "min_amount": 25.0,
        "max_amount": 75.0,
        "currency": "USD",
    }
    assert prefs_after_intake["age"] == 32
    assert prefs_after_intake["party_type"] == "couple"
    assert prefs_after_intake["is_complete"] is True

    # -- Turn 7: specialist dispatch -----------------------------------------
    reply7 = _primed_turn(
        client,
        harness,
        conversation_id,
        "Give me the plan.",
        extraction=_noop_extraction(),
        qualification=_qualification_batch(),
    )
    assert reply7["agent"] == "proposal_specialist"
    assert reply7["content"].strip(), "specialist must emit a non-empty reply"

    state_after_plan = client.get(f"/conversations/{conversation_id}").json()["state"]
    first_batch_id = state_after_plan["ingest_batch_id"]
    assert first_batch_id, "specialist_plan must stamp an ingest_batch_id"
    assert state_after_plan["proposal_summary"] is not None
    assert state_after_plan["proposal_summary"]["activities"], (
        "specialist must return at least one qualified activity"
    )

    # -- Turn 8: refinement — tighter budget --------------------------------
    reply8 = _primed_turn(
        client,
        harness,
        conversation_id,
        "Keep everything under $50",
        extraction=_turn8_refinement_extraction(),
        qualification=_qualification_batch(),
    )
    assert reply8["agent"] == "proposal_specialist"

    state_after_refine1 = client.get(f"/conversations/{conversation_id}").json()["state"]
    assert state_after_refine1["preferences"]["budget"]["max_amount"] == 50.0
    second_batch_id = state_after_refine1["ingest_batch_id"]
    assert second_batch_id and second_batch_id != first_batch_id, (
        "refinement must trigger a fresh ingest_batch_id (specialist re-dispatch)"
    )

    # -- Turn 9: refinement — swap galleries for music ----------------------
    reply9 = _primed_turn(
        client,
        harness,
        conversation_id,
        "Drop galleries, I want live music instead",
        extraction=_turn9_refinement_extraction(),
        qualification=_qualification_batch(),
    )
    assert reply9["agent"] == "proposal_specialist"

    state_after_refine2 = client.get(f"/conversations/{conversation_id}").json()["state"]
    third_batch_id = state_after_refine2["ingest_batch_id"]
    assert third_batch_id and third_batch_id != second_batch_id, (
        "second refinement must also bump the ingest_batch_id"
    )
    assert set(state_after_refine2["preferences"]["interests"]) == {"music", "food"}
    excludes_lower = {item.lower() for item in state_after_refine2["preferences"]["hard_excludes"]}
    assert "galleries" in excludes_lower

    # -- History: 9 user + 9 assistant = 18 entries -------------------------
    final_conversation = client.get(f"/conversations/{conversation_id}").json()
    history = final_conversation["history"]
    assert len(history) == 18, f"expected 18 history entries, got {len(history)}"
    user_turns = [turn for turn in history if turn["role"] == "user"]
    assistant_turns = [turn for turn in history if turn["role"] == "assistant"]
    assert len(user_turns) == 9
    assert len(assistant_turns) == 9

    # -- Usage endpoint: per-agent breakdown --------------------------------
    usage = client.get(f"/conversations/{conversation_id}/usage").json()
    assert usage["conversation_id"] == conversation_id
    agent_names = {entry["agent"] for entry in usage["agents"]}
    assert "concierge_intake" in agent_names, "intake usage must be tracked"
    assert "proposal_specialist" in agent_names, "specialist usage must be tracked"
    intake_usage = next(
        entry for entry in usage["agents"] if entry["agent"] == "concierge_intake"
    )
    assert intake_usage["input_tokens"] > 0 or intake_usage["output_tokens"] > 0

    # -- Cost endpoint: per-agent totals ------------------------------------
    cost = client.get(f"/conversations/{conversation_id}/cost").json()
    assert cost["conversation_id"] == conversation_id
    assert isinstance(cost["agents"], list) and cost["agents"]
    cost_agent_names = {entry["agent"] for entry in cost["agents"]}
    assert "concierge_intake" in cost_agent_names
    assert "proposal_specialist" in cost_agent_names
    assert "total_cost_usd" in cost
    assert cost["total_cost_usd"] >= 0.0
    for agent_cost in cost["agents"]:
        assert agent_cost["total_cost_usd"] >= 0.0
