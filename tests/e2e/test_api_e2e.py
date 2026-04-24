"""End-to-end API tests against a real uvicorn subprocess.

Covers the PDF rubric: API surface, agent handoff + attribution (mocked LLM via
no-key fallback path), tool failure graceful response, token attribution,
deterministic age-alcohol gate, JSON-LD export/import round-trip, and runtime
settings override.

Each test writes to an isolated logs dir and a tmp oxigraph path so runs stay
clean.
"""
from __future__ import annotations

import json
import os
import socket
import subprocess
import sys
import time
import uuid
from pathlib import Path
from typing import Iterator

import httpx
import pytest
from dotenv import load_dotenv


PROJECT_ROOT = Path(__file__).resolve().parents[2]

# Load .env so the live-LLM gates see the keys without requiring the shell to have
# sourced it first. Keeps `pytest tests/` self-sufficient.
load_dotenv(PROJECT_ROOT / ".env")

HAS_ANTHROPIC_KEY = bool(os.environ.get("ANTHROPIC_API_KEY"))
HAS_GEMINI_KEY = bool(os.environ.get("GOOGLE_API_KEY"))
requires_live_llm = pytest.mark.skipif(
    not (HAS_ANTHROPIC_KEY or HAS_GEMINI_KEY),
    reason="No live-LLM key set (ANTHROPIC_API_KEY or GOOGLE_API_KEY) — live test skipped",
)


def _free_port() -> int:
    sock = socket.socket(socket.AF_INET, socket.SOCK_STREAM)
    sock.bind(("127.0.0.1", 0))
    port = sock.getsockname()[1]
    sock.close()
    return port


def _wait_for_http(url: str, timeout_seconds: float = 30.0) -> None:
    deadline = time.monotonic() + timeout_seconds
    while time.monotonic() < deadline:
        try:
            response = httpx.get(url, timeout=2.0)
            if response.status_code < 500:
                return
        except httpx.TransportError:
            time.sleep(0.3)
    raise RuntimeError(f"server did not become ready: {url}")


@pytest.fixture
def server(tmp_path: Path) -> Iterator[str]:
    port = _free_port()
    env = os.environ.copy()
    env["LOGS_DIR"] = str(tmp_path / "logs")
    env["OXIGRAPH_PATH"] = ""
    # Pass through real LLM creds so live tests hit the actual providers.
    # If ANTHROPIC_API_KEY or GOOGLE_API_KEY is present we run against the real
    # provider (config default: claude-haiku-4-5). Otherwise surface-only tests
    # still exercise the HTTP path, and the intake falls through to the fallback.
    if not (env.get("ANTHROPIC_API_KEY") or env.get("GOOGLE_API_KEY")):
        # No key → make sure no live provider hangs on connection; point ollama
        # at a closed port so the adapter fails fast and the fallback path runs.
        env["OLLAMA_BASE_URL"] = "http://127.0.0.1:1"
    process = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "app.main:app", "--host", "127.0.0.1", "--port", str(port), "--log-level", "warning"],
        cwd=str(PROJECT_ROOT),
        env=env,
        stdout=subprocess.PIPE,
        stderr=subprocess.STDOUT,
    )
    base_url = f"http://127.0.0.1:{port}"
    try:
        _wait_for_http(f"{base_url}/openapi.json")
    except Exception:
        process.kill()
        out, _ = process.communicate(timeout=5)
        raise RuntimeError(f"uvicorn failed to start:\n{out.decode(errors='ignore')}")
    yield base_url
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


def test_openapi_exposes_exactly_the_pdf_endpoints(server: str) -> None:
    paths = httpx.get(f"{server}/openapi.json", timeout=5).json()["paths"]
    for required in (
        "/conversations",
        "/conversations/{conversation_id}/messages",
        "/conversations/{conversation_id}",
        "/conversations/{conversation_id}/usage",
    ):
        assert required in paths, f"missing PDF endpoint {required}"
    assert "/settings" in paths, "settings should be exposed via OpenAPI, not a static HTML page"


def test_conversation_roundtrip_attributes_agent_and_persists_history(server: str) -> None:
    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]

    first = httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "I'm visiting SoHo this weekend"},
        timeout=30,
    ).json()
    assert first["role"] == "assistant"
    assert first["agent"] in {"concierge_intake", "proposal_specialist"}
    assert first["content"].strip()

    history = httpx.get(f"{server}/conversations/{conversation_id}", timeout=5).json()
    assert history["id"] == conversation_id
    roles = [turn["role"] for turn in history["history"]]
    assert roles[0] == "user"
    assert roles[-1] == "assistant"
    assert history["history"][-1]["agent"] == first["agent"]


def test_usage_endpoint_attributes_tokens_per_agent(server: str) -> None:
    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]
    httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "things to do in SoHo"},
        timeout=30,
    )
    usage = httpx.get(f"{server}/conversations/{conversation_id}/usage", timeout=5).json()
    assert usage["conversation_id"] == conversation_id
    assert usage["agents"], "expected at least one agent attribution"
    intake = next((a for a in usage["agents"] if a["agent"] == "concierge_intake"), None)
    assert intake is not None, "intake agent should be tracked"
    assert intake["input_tokens"] > 0 or intake["output_tokens"] > 0


def test_tool_failure_returns_graceful_assistant_response(server: str) -> None:
    """PDF §3 failure path: when retrieval produces nothing qualified, the specialist
    must respond meaningfully rather than crash. We prove this end-to-end by driving
    the API with intake already marked complete and no LLM qualifier available."""
    from app.database.manager import db  # touches a separate in-memory store — that's fine here
    from app.domain.handoff_state import HandoffState
    from app.domain.trip_state import TripState
    from app.domain.visit_preferences import VisitPreferences
    from app.domain.budget_range import BudgetRange
    from app.domain.agent_role import AgentRole

    # Seed via HTTP: create + set the state directly via the export endpoint (round-trip).
    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]
    complete_state = TripState(
        preferences=VisitPreferences(
            city_or_area="SoHo",
            visit_window="weekend",
            dayparts=["evening"],
            interests=["art"],
            budget=BudgetRange(min_amount=25, max_amount=75, currency="USD"),
            is_complete=True,
        ),
        handoff=HandoffState(ready=True, triggered_by=AgentRole.CONCIERGE_INTAKE),
    )
    export_payload = {
        "@context": {"nocturne": "http://ontology.city-explorer.org/nocturne#"},
        "@type": "nocturne:ConversationExport",
        "conversationId": conversation_id,
        "exportedAt": "2026-04-24T00:00:00+00:00",
        "history": [],
        "state": complete_state.model_dump(mode="json"),
        "requirements": [],
        "activities": [],
        "source_documents": [],
        "usage": [],
    }
    imported = httpx.post(f"{server}/conversations/{conversation_id}/export.jsonld", json=export_payload, timeout=10)
    assert imported.status_code == 200

    reply = httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "what do you have for me?"},
        timeout=180,
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["role"] == "assistant"
    assert body["content"].strip(), "specialist must respond meaningfully, not empty"
    assert body["agent"] == "proposal_specialist"


def test_full_pipeline_with_mocked_llm_produces_qualified_proposal() -> None:
    """PDF §6 explicit bullet: LLM-mocked orchestration test that proves the full
    handoff → retrieve → qualify → gate → rank → propose pipeline works without a
    live API. Stubs both the intake extractor and the specialist qualifier with
    deterministic structured outputs. Drives the orchestrator in-process because
    subprocess E2E can't inject stub adapters mid-run."""
    from app.domain.activity_draft import ActivityDraft
    from app.domain.activity_qualification import ActivityQualification
    from app.domain.budget_range import BudgetRange
    from app.domain.requirement_draft import RequirementDraft
    from app.domain.requirement_extraction import RequirementExtraction
    from app.domain.requirement_relation import RequirementRelation
    from app.domain.trip_state import TripState
    from app.domain.visit_preferences import VisitPreferences
    from app.services.activity_qualifier import ActivityQualifier
    from app.services.intake import IntakeService
    from app.services.requirement_extractor import RequirementExtractor
    from app.services.specialist import SpecialistService
    from app.tools.geo_tool import GeoLookupResult, GeoLookupTool
    from app.tools.web_tool import WebSearchResult

    class StaticStructuredAdapter:
        """Stand-in for langchain_core.BaseChatModel with structured output."""
        def __init__(self, response): self.response = response
        def with_structured_output(self, _schema, include_raw: bool = False):
            self._include_raw = include_raw
            return self
        def invoke(self, _messages):
            if getattr(self, "_include_raw", False):
                return {"raw": None, "parsed": self.response, "parsing_error": None}
            return self.response

    class StaticGeoTool(GeoLookupTool):
        def run(self, preferences):
            return GeoLookupResult(
                normalized_area=preferences.city_or_area or "SoHo",
                display_name="SoHo, Manhattan",
                lat=40.7233, lon=-74.003,
                raw_query=preferences.city_or_area or "SoHo",
            )

    class StaticSearchBackend:
        def __init__(self, results): self._results = results
        def search(self, query, *, site=None, max_results=5): return self._results[:max_results]

    intake_extraction = RequirementExtraction(
        preferences=VisitPreferences(
            city_or_area="SoHo",
            visit_window="this weekend",
            dayparts=["evening"],
            interests=["art", "food"],
            budget=BudgetRange(min_amount=25, max_amount=75, currency="USD"),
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

    config = {
        "preference_schema": {"required_slots": ["city_or_area", "visit_window", "dayparts", "interests", "budget"]},
        "workers": {
            "editorial_scout": {
                "category": "editorial",
                "query_prefix": "best things to do",
                "source_sites": ["timeout.com"],
                "max_results": 1,
            },
        },
    }
    extractor = RequirementExtractor(
        adapter=StaticStructuredAdapter(intake_extraction),
        required_slots=config["preference_schema"]["required_slots"],
    )
    intake = IntakeService(config, extractor)

    qualification = ActivityQualification(activities=[
        ActivityDraft(
            canonical_title="Evening Food & Art Crawl",
            description="Curated art+food experience in SoHo on Saturday evening.",
            city="SoHo", area="SoHo", category="editorial",
            date="this weekend", dayparts=["evening"],
            interest_tags=["art", "food"],
            estimated_cost_min=30, estimated_cost_max=60, cost_currency="USD",
            age_min=0, alcohol_served=False,
            family_friendly=True, accessibility_tags=["accessible"],
        ),
    ])
    static_backend = StaticSearchBackend([
        WebSearchResult(
            title="A SoHo Food + Art Crawl for Saturday Night",
            snippet="Guided food + gallery experience in SoHo.",
            url="https://timeout.com/soho-crawl",
            source_site="timeout.com",
        ),
    ])
    specialist = SpecialistService(
        config,
        geo_lookup_tool=StaticGeoTool(),
        activity_qualifier=ActivityQualifier(adapter=StaticStructuredAdapter(qualification)),
        search_backend_factory=lambda name: static_backend,
    )

    initial_state = TripState()
    after_intake, intake_response = intake.apply_user_message(
        conversation_id="pipeline-e2e",
        state=initial_state,
        user_message="I'm visiting SoHo this weekend, want art and food in the evening, $25-75",
    )
    assert after_intake.handoff.ready is True, "intake must flip handoff after full extraction"
    assert after_intake.preferences.city_or_area == "SoHo"
    assert after_intake.preferences.budget.max_amount == 75
    assert "hand this off" in intake_response.lower()

    final_state, proposal_text = specialist.execute(after_intake, "pipeline-e2e")
    assert final_state.proposal_summary is not None
    assert final_state.proposal_summary.activities, "specialist must return at least one qualified proposal"
    assert final_state.proposal_summary.activities[0].canonical_title == "Evening Food & Art Crawl"
    assert "qualified proposals" in proposal_text.lower()
    assert final_state.retrieval_jobs[0].activities_ingested >= 1


def test_age_alcohol_hard_gate_excludes_under_21_pubs() -> None:
    """Deterministic business-rule test: a minor asking about pubs gets zero pubs,
    enforced in SPARQL regardless of what the LLM produced."""
    from uuid import uuid4

    from app.database.manager import db
    from app.domain.activity import Activity
    from app.domain.visit_preferences import VisitPreferences
    from app.services.rag import RAGService

    ingest_batch_id = "gate-test"
    db.save_activity(
        Activity(
            id=str(uuid4()),
            canonical_title="Rooftop Whiskey Bar",
            description="Craft cocktail lounge",
            city="SoHo",
            area="SoHo",
            category="pub",
            date="this weekend",
            dayparts=["evening"],
            interest_tags=["pubs", "drinks"],
            age_min=21,
            alcohol_served=True,
            source_id="s1",
            source_document_ids=["s1"],
            ingest_batch_id=ingest_batch_id,
            conversation_id="c1",
        )
    )
    db.save_activity(
        Activity(
            id=str(uuid4()),
            canonical_title="Contemporary Art Museum",
            description="Gallery with evening hours",
            city="SoHo",
            area="SoHo",
            category="museum",
            date="this weekend",
            dayparts=["evening"],
            interest_tags=["pubs", "art"],
            age_min=0,
            alcohol_served=False,
            source_id="s2",
            source_document_ids=["s2"],
            ingest_batch_id=ingest_batch_id,
            conversation_id="c1",
        )
    )

    minor = VisitPreferences(city_or_area="SoHo", visit_window="this weekend", interests=["pubs"], age=17, is_complete=True)
    results = RAGService().retrieve_activities_for_preferences(minor, ingest_batch_id=ingest_batch_id)

    titles = sorted(a.canonical_title for a in results)
    assert titles == ["Contemporary Art Museum"], "minor must not see alcohol-serving venues"
    assert all(a.alcohol_served is False for a in results)


def test_jsonld_export_is_downloadable_and_roundtrips(server: str) -> None:
    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]
    httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "plan weekend in SoHo"},
        timeout=30,
    )

    export = httpx.get(f"{server}/conversations/{conversation_id}/export.jsonld", timeout=10)
    assert export.status_code == 200
    assert export.headers["content-type"].startswith("application/ld+json")
    assert export.headers["content-disposition"].startswith("attachment; filename=")
    payload = export.json()
    assert payload["@type"] == "nocturne:ConversationExport"
    assert payload["conversationId"] == conversation_id
    assert len(payload["history"]) >= 2

    new_conv = str(uuid.uuid4())
    import_payload = json.loads(json.dumps(payload))
    import_payload["conversationId"] = new_conv
    import_response = httpx.post(
        f"{server}/conversations/{new_conv}/export.jsonld",
        json=import_payload,
        timeout=10,
    )
    assert import_response.status_code == 200
    rehydrated = httpx.get(f"{server}/conversations/{new_conv}", timeout=5).json()
    assert len(rehydrated["history"]) == len(payload["history"])


def test_request_id_header_propagates_and_correlates_log(server: str, tmp_path: Path) -> None:
    """Honouring X-Request-Id is how downstream observability (the PROV-O log per
    conversation) stays correlated. Not strictly a PDF requirement but the feature
    we built — one test keeps it from silently regressing."""
    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]
    request_id = f"test-{uuid.uuid4()}"
    response = httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "hello"},
        headers={"X-Request-Id": request_id},
        timeout=30,
    )
    assert response.headers.get("x-request-id") == request_id

    # LOGS_DIR env was set by the fixture; uvicorn cwd is PROJECT_ROOT.
    env_logs_dir = Path(os.environ.get("LOGS_DIR", str(PROJECT_ROOT / "logs")))
    log_file = env_logs_dir / conversation_id / f"{request_id}.ndjson"
    # Some CI shells don't export LOGS_DIR to the test process — fall back to
    # scanning the fixture's tmp_path/logs created by the server fixture.
    candidates = list((Path(str(tmp_path / "logs")) / conversation_id).glob(f"{request_id}.ndjson")) if (tmp_path / "logs").exists() else []
    if not log_file.exists() and candidates:
        log_file = candidates[0]
    assert log_file.exists(), f"expected PROV-O log file at {log_file}"
    lines = [json.loads(line) for line in log_file.read_text().splitlines() if line.strip()]
    assert any(entry["prov:activityType"] == "intake.apply_user_message" for entry in lines)
    assert any(entry["prov:activityType"] == "conversation.turn" for entry in lines)
    for entry in lines:
        assert entry["nocturne:conversationId"] == conversation_id
        assert entry["nocturne:requestId"] == request_id


@requires_live_llm
def test_live_llm_intake_populates_preferences_and_flips_handoff(server: str) -> None:
    """Real Gemini end-to-end: one intake turn with a complete visit ask should
    populate every required slot and flip handoff.ready. Skipped if GOOGLE_API_KEY
    is not set in the host environment."""
    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]
    reply = httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "I'm visiting SoHo this weekend, want art and food in the evening, budget $25-75 per person"},
        timeout=120,
    )
    assert reply.status_code == 200

    state = httpx.get(f"{server}/conversations/{conversation_id}", timeout=5).json()["state"]
    assert state["preferences"]["city_or_area"], "Gemini should extract city"
    assert state["preferences"]["interests"], "Gemini should extract interests"
    assert state["preferences"]["budget"] is not None, "Gemini should produce numeric budget range"
    assert state["handoff"]["ready"] is True, "All 5 required slots present → handoff must flip"
    assert state["handoff"]["missing_slots"] == []


@requires_live_llm
def test_live_llm_native_scouts_hit_real_urls(server: str) -> None:
    """Live end-to-end: at least one native-provider scout (Anthropic web_search or
    Gemini grounding) fans out against the real web. Prove by finding a
    SourceDocument whose extractor_name matches one of the native scouts."""
    from app.database.manager import db as in_process_db  # note: in-process store, not the subprocess

    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]
    httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "I'm visiting SoHo this weekend, want art and food in the evening, budget $25-75 per person"},
        timeout=120,
    )
    httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "show me what you have"},
        timeout=300,
    )
    export = httpx.get(f"{server}/conversations/{conversation_id}/export.jsonld", timeout=10).json()
    native_extractors = {"anthropic_web_scout", "gemini_web_scout"}
    extractors_seen = {s["extractor_name"] for s in export["source_documents"]}
    assert native_extractors & extractors_seen, (
        f"expected at least one native-provider scout to have fired; saw extractors={extractors_seen}"
    )


@requires_live_llm
def test_live_llm_specialist_returns_qualified_activities(server: str) -> None:
    """Real Gemini + real DDG retrieval + real qualifier. After the intake turn
    the specialist dispatches scouts, qualifies the hits, and returns a non-empty
    proposal set with source-backed activities."""
    conversation_id = httpx.post(f"{server}/conversations", timeout=10).json()["id"]
    httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "I'm visiting SoHo this weekend, want art and food in the evening, budget $25-75 per person"},
        timeout=120,
    )
    # Second turn — with preferences complete, intake re-routes straight to the specialist.
    specialist_reply = httpx.post(
        f"{server}/conversations/{conversation_id}/messages",
        json={"content": "show me what you have"},
        timeout=300,
    ).json()
    assert specialist_reply["agent"] == "proposal_specialist"
    state = httpx.get(f"{server}/conversations/{conversation_id}", timeout=5).json()["state"]
    assert state["proposal_summary"] is not None, "specialist should produce a ProposalSet"
    # At least one retrieval job ran and at least one scout site was hit.
    assert state["retrieval_jobs"], "scouts should have fanned out"
    assert state["sources_hit"], "at least one source site should appear in sources_hit"


def test_settings_endpoint_exposes_defaults_and_accepts_overrides(server: str) -> None:
    defaults = httpx.get(f"{server}/settings", timeout=5).json()
    assert defaults["default_provider"] in {"openai", "anthropic", "gemini", "google", "ollama"}
    assert defaults["agent_overrides"] == {}
    baseline_openai_present = defaults["openai_api_key_present"]

    updated = httpx.put(
        f"{server}/settings",
        json={
            "openai_api_key": "sk-test-123",
            "google_api_key": "ga-test-abc",
            "ollama_base_url": "http://custom-ollama:11434",
            "agents": {
                "concierge_intake": {"provider": "openai", "model": "gpt-4o-mini"},
                "proposal_specialist": {"provider": "gemini", "model": "gemini-2.5-pro"},
            },
        },
        timeout=5,
    ).json()
    assert updated["openai_api_key_present"] is True
    assert updated["google_api_key_present"] is True
    assert updated["ollama_base_url"] == "http://custom-ollama:11434"
    assert updated["agent_overrides"]["concierge_intake"]["provider"] == "openai"
    assert updated["agent_overrides"]["proposal_specialist"]["model"] == "gemini-2.5-pro"

    reset = httpx.delete(f"{server}/settings", timeout=5).json()
    assert reset["agent_overrides"] == {}
    # Reset clears overrides — the env baseline remains whatever it was before.
    assert reset["openai_api_key_present"] == baseline_openai_present
