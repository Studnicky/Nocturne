"""End-to-end API scenarios driven against a real uvicorn subprocess.

Each scenario is a user journey that asserts several PDF rubric bullets at
once — API surface, agent handoff + attribution, graceful failure, PROV-O
log propagation, JSON-LD round-trip, runtime settings, cost attribution.
This file supersedes the earlier one-test-per-bullet layout.

Tests tagged with ``@requires_live_llm`` are skipped when no provider key is
set; everything else runs against the keyless fallback path so the HTTP
surface is exercised deterministically.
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
load_dotenv(PROJECT_ROOT / ".env")

HAS_ANTHROPIC_KEY = bool(os.environ.get("ANTHROPIC_API_KEY"))
HAS_GEMINI_KEY = bool(os.environ.get("GOOGLE_API_KEY"))
requires_live_llm = pytest.mark.skipif(
    not (HAS_ANTHROPIC_KEY or HAS_GEMINI_KEY),
    reason="No live-LLM key set (ANTHROPIC_API_KEY or GOOGLE_API_KEY) — live test skipped",
)
live_llm = pytest.mark.live_llm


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
def server(tmp_path: Path) -> Iterator[tuple[str, Path]]:
    port = _free_port()
    logs_dir = tmp_path / "logs"
    env = os.environ.copy()
    env["LOGS_DIR"] = str(logs_dir)
    env["OXIGRAPH_PATH"] = ""
    # If no live key is present, clear any half-configured provider keys so the
    # intake adapter falls through to the keyless fallback path.
    if not (env.get("ANTHROPIC_API_KEY") or env.get("GOOGLE_API_KEY")):
        env.pop("OPENAI_API_KEY", None)
        env.pop("ANTHROPIC_API_KEY", None)
    process = subprocess.Popen(
        [
            sys.executable,
            "-m",
            "uvicorn",
            "app.main:app",
            "--host",
            "127.0.0.1",
            "--port",
            str(port),
            "--log-level",
            "warning",
        ],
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
    yield base_url, logs_dir
    process.terminate()
    try:
        process.wait(timeout=5)
    except subprocess.TimeoutExpired:
        process.kill()


# ---------------------------------------------------------------------------
# Scenario 1: API surface + conversation round-trip + agent attribution
# ---------------------------------------------------------------------------


def test_scenario_api_surface_and_intake_roundtrip(server: tuple[str, Path]) -> None:
    """Covers PDF §3 API surface, §4 agent attribution, and conversation history
    persistence in one journey.
    """
    base_url, _ = server

    paths = httpx.get(f"{base_url}/openapi.json", timeout=5).json()["paths"]
    for required in (
        "/conversations",
        "/conversations/{conversation_id}/messages",
        "/conversations/{conversation_id}",
        "/conversations/{conversation_id}/usage",
    ):
        assert required in paths, f"missing PDF endpoint {required}"
    assert "/settings" in paths, "settings should be exposed via OpenAPI"

    conversation_id = httpx.post(f"{base_url}/conversations", timeout=10).json()["id"]

    first = httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={"content": "I'm visiting SoHo this weekend"},
        timeout=30,
    ).json()
    assert first["role"] == "assistant"
    assert first["agent"] in {"concierge_intake", "proposal_specialist"}
    assert first["content"].strip(), "vague intake must still produce a follow-up"

    history = httpx.get(f"{base_url}/conversations/{conversation_id}", timeout=5).json()
    assert history["id"] == conversation_id
    roles = [turn["role"] for turn in history["history"]]
    assert roles[0] == "user"
    assert roles[-1] == "assistant"
    assert history["history"][-1]["agent"] == first["agent"]


# ---------------------------------------------------------------------------
# Scenario 2: usage + cost + X-Request-Id propagation + PROV-O log
# ---------------------------------------------------------------------------


def test_scenario_usage_cost_and_request_id_correlation(
    server: tuple[str, Path], tmp_path: Path
) -> None:
    """Single scenario covers three observability rubric items:
      1. ``/usage`` attributes input/output tokens per agent,
      2. ``/cost`` reports per-agent and total USD cost,
      3. ``X-Request-Id`` round-trips in the response header and correlates
         every entry in the per-conversation PROV-O log.
    """
    base_url, logs_dir = server

    conversation_id = httpx.post(f"{base_url}/conversations", timeout=10).json()["id"]
    request_id = f"test-{uuid.uuid4()}"
    response = httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={"content": "things to do in SoHo"},
        headers={"X-Request-Id": request_id},
        timeout=30,
    )
    assert response.status_code == 200
    assert response.headers.get("x-request-id") == request_id

    usage = httpx.get(f"{base_url}/conversations/{conversation_id}/usage", timeout=5).json()
    assert usage["conversation_id"] == conversation_id
    assert usage["agents"], "expected at least one agent attribution"
    intake = next((a for a in usage["agents"] if a["agent"] == "concierge_intake"), None)
    assert intake is not None, "intake agent should be tracked"
    assert intake["input_tokens"] > 0 or intake["output_tokens"] > 0

    cost = httpx.get(f"{base_url}/conversations/{conversation_id}/cost", timeout=5).json()
    assert cost["conversation_id"] == conversation_id
    assert isinstance(cost["agents"], list) and cost["agents"], "cost should attribute per-agent"
    assert "total_cost_usd" in cost
    assert cost["total_cost_usd"] >= 0.0

    log_file = logs_dir / conversation_id / f"{request_id}.ndjson"
    assert log_file.exists(), f"expected PROV-O log file at {log_file}"
    lines = [json.loads(line) for line in log_file.read_text().splitlines() if line.strip()]
    assert any(entry["prov:activityType"] == "intake.apply_user_message" for entry in lines)
    assert any(entry["prov:activityType"] == "conversation.turn" for entry in lines)
    for entry in lines:
        assert entry["nocturne:conversationId"] == conversation_id
        assert entry["nocturne:requestId"] == request_id


# ---------------------------------------------------------------------------
# Scenario 3: complete-state handoff → specialist responds meaningfully even
# when no LLM qualifier is wired (graceful failure path).
# ---------------------------------------------------------------------------


def test_scenario_seeded_full_handoff_returns_specialist_reply(
    server: tuple[str, Path],
) -> None:
    """PDF §3 failure path: a complete TripState is imported via the JSON-LD
    endpoint, then the next user message should be answered by the specialist
    without crashing even when retrieval produces nothing qualified."""
    base_url, _ = server

    conversation_id = httpx.post(f"{base_url}/conversations", timeout=10).json()["id"]

    complete_state = {
        "preferences": {
            "city_or_area": "SoHo",
            "visit_window": "weekend",
            "dayparts": ["evening"],
            "interests": ["art"],
            "budget": {"min_amount": 25, "max_amount": 75, "currency": "USD"},
            "age": 28,
            "party_type": "couple",
            "is_complete": True,
        },
        "handoff": {"ready": True, "triggered_by": "concierge_intake"},
    }
    export_payload = {
        "@context": {"nocturne": "http://ontology.city-explorer.org/nocturne#"},
        "@type": "nocturne:ConversationExport",
        "conversationId": conversation_id,
        "exportedAt": "2026-04-24T00:00:00+00:00",
        "history": [],
        "state": complete_state,
        "requirements": [],
        "activities": [],
        "source_documents": [],
        "usage": [],
    }
    imported = httpx.post(
        f"{base_url}/conversations/{conversation_id}/export.jsonld",
        json=export_payload,
        timeout=10,
    )
    assert imported.status_code == 200

    reply = httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={"content": "what do you have for me?"},
        timeout=180,
    )
    assert reply.status_code == 200
    body = reply.json()
    assert body["role"] == "assistant"
    assert body["content"].strip(), "specialist must respond meaningfully, not empty"
    assert body["agent"] == "proposal_specialist"


# ---------------------------------------------------------------------------
# Scenario 4: JSON-LD export/import round-trip.
# ---------------------------------------------------------------------------


def test_scenario_jsonld_export_roundtrip(server: tuple[str, Path]) -> None:
    base_url, _ = server

    conversation_id = httpx.post(f"{base_url}/conversations", timeout=10).json()["id"]
    httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={"content": "plan weekend in SoHo"},
        timeout=30,
    )

    export = httpx.get(f"{base_url}/conversations/{conversation_id}/export.jsonld", timeout=10)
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
        f"{base_url}/conversations/{new_conv}/export.jsonld",
        json=import_payload,
        timeout=10,
    )
    assert import_response.status_code == 200
    rehydrated = httpx.get(f"{base_url}/conversations/{new_conv}", timeout=5).json()
    assert len(rehydrated["history"]) == len(payload["history"])


# ---------------------------------------------------------------------------
# Scenario 5: runtime settings override + reset.
# ---------------------------------------------------------------------------


def test_scenario_settings_override_and_reset(server: tuple[str, Path]) -> None:
    base_url, _ = server

    defaults = httpx.get(f"{base_url}/settings", timeout=5).json()
    assert defaults["default_provider"] in {"openai", "anthropic", "gemini", "google"}
    assert defaults["agent_overrides"] == {}
    baseline_openai_present = defaults["openai_api_key_present"]

    updated = httpx.put(
        f"{base_url}/settings",
        json={
            "openai_api_key": "sk-test-123",
            "google_api_key": "ga-test-abc",
            "agents": {
                "concierge_intake": {"provider": "openai", "model": "gpt-4o-mini"},
                "proposal_specialist": {"provider": "gemini", "model": "gemini-2.5-pro"},
            },
        },
        timeout=5,
    ).json()
    assert updated["openai_api_key_present"] is True
    assert updated["google_api_key_present"] is True
    assert updated["agent_overrides"]["concierge_intake"]["provider"] == "openai"
    assert updated["agent_overrides"]["proposal_specialist"]["model"] == "gemini-2.5-pro"

    reset = httpx.delete(f"{base_url}/settings", timeout=5).json()
    assert reset["agent_overrides"] == {}
    # Reset clears overrides — the env baseline for api-key presence remains.
    assert reset["openai_api_key_present"] == baseline_openai_present


# ---------------------------------------------------------------------------
# Live-LLM scenarios — gated behind the marker. These hit real providers.
# ---------------------------------------------------------------------------


@live_llm
@requires_live_llm
def test_scenario_live_llm_intake_populates_preferences_and_flips_handoff(
    server: tuple[str, Path],
) -> None:
    """Real Gemini end-to-end: one intake turn with a complete visit ask should
    populate every required slot and flip handoff.ready."""
    base_url, _ = server
    conversation_id = httpx.post(f"{base_url}/conversations", timeout=10).json()["id"]
    reply = httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={
            "content": (
                "I'm visiting SoHo this weekend with my partner, want art and food in "
                "the evening, budget $25-75 per person. I'm 28."
            )
        },
        timeout=120,
    )
    assert reply.status_code == 200

    state = httpx.get(f"{base_url}/conversations/{conversation_id}", timeout=5).json()["state"]
    assert state["preferences"]["city_or_area"], "Gemini should extract city"
    assert state["preferences"]["interests"], "Gemini should extract interests"
    assert state["preferences"]["budget"] is not None, "Gemini should produce numeric budget range"
    assert state["handoff"]["ready"] is True, "All required slots present → handoff must flip"
    assert state["handoff"]["missing_slots"] == []


@live_llm
@requires_live_llm
def test_scenario_live_llm_native_scouts_hit_real_urls(server: tuple[str, Path]) -> None:
    """Live end-to-end: at least one native-provider scout (Anthropic web_search
    or Gemini grounding) fans out against the real web. Prove by finding a
    SourceDocument whose extractor_name matches one of the native scouts."""
    base_url, _ = server
    conversation_id = httpx.post(f"{base_url}/conversations", timeout=10).json()["id"]
    httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={
            "content": (
                "I'm visiting SoHo this weekend with my partner, want art and food in "
                "the evening, budget $25-75 per person. I'm 28."
            )
        },
        timeout=120,
    )
    httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={"content": "show me what you have"},
        timeout=300,
    )
    export = httpx.get(
        f"{base_url}/conversations/{conversation_id}/export.jsonld", timeout=10
    ).json()
    native_extractors = {"anthropic_web_scout", "gemini_web_scout"}
    extractors_seen = {s["extractor_name"] for s in export["source_documents"]}
    assert native_extractors & extractors_seen, (
        f"expected at least one native-provider scout to have fired; saw extractors={extractors_seen}"
    )


@live_llm
@requires_live_llm
def test_scenario_live_llm_specialist_returns_qualified_activities(
    server: tuple[str, Path],
) -> None:
    """Real Gemini + real DDG retrieval + real qualifier. After the intake turn
    the specialist dispatches scouts, qualifies the hits, and returns a
    non-empty proposal set with source-backed activities."""
    base_url, _ = server
    conversation_id = httpx.post(f"{base_url}/conversations", timeout=10).json()["id"]
    httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={
            "content": (
                "I'm visiting SoHo this weekend with my partner, want art and food in "
                "the evening, budget $25-75 per person. I'm 28."
            )
        },
        timeout=120,
    )
    specialist_reply = httpx.post(
        f"{base_url}/conversations/{conversation_id}/messages",
        json={"content": "show me what you have"},
        timeout=300,
    ).json()
    assert specialist_reply["agent"] == "proposal_specialist"
    state = httpx.get(f"{base_url}/conversations/{conversation_id}", timeout=5).json()["state"]
    assert state["proposal_summary"] is not None, "specialist should produce a ProposalSet"
    assert state["retrieval_jobs"], "scouts should have fanned out"
    assert state["sources_hit"], "at least one source site should appear in sources_hit"
