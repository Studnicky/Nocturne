"""Readiness check covers the misconfiguration edge that would otherwise
surface as an opaque 500 on the first ``POST /conversations/{id}/messages``.

We resolve the effective ``(provider, key)`` per agent from YAML + runtime
overrides + ``Settings`` and must produce a 503 body that tells operators
*which* agent is broken, *which* env var is missing, and *exactly* how to
inject a key at runtime.
"""
from __future__ import annotations

import json

import pytest

from app.core.readiness import (
    AgentReadiness,
    ReadinessSnapshot,
    format_http_detail,
    readiness_snapshot,
)


@pytest.fixture(autouse=True)
def _reset_runtime_overrides():
    from app.core.runtime_overrides import RuntimeOverrideStore

    RuntimeOverrideStore.reset()
    yield
    RuntimeOverrideStore.reset()


def test_readiness_is_ready_when_settings_key_present(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import readiness as readiness_module

    snapshot_settings = readiness_module.settings.model_copy(
        update={"anthropic_api_key": "sk-present"}
    )
    monkeypatch.setattr(readiness_module, "settings", snapshot_settings)
    snapshot = readiness_snapshot()
    assert snapshot.is_ready, snapshot
    assert all(a.has_key for a in snapshot.agents)


def test_readiness_reports_missing_agents_when_all_keys_absent(monkeypatch: pytest.MonkeyPatch) -> None:
    from app.core import readiness as readiness_module

    stripped = readiness_module.settings.model_copy(
        update={
            "anthropic_api_key": None,
            "openai_api_key": None,
            "google_api_key": None,
        }
    )
    monkeypatch.setattr(readiness_module, "settings", stripped)
    snapshot = readiness_snapshot()
    assert not snapshot.is_ready
    assert len(snapshot.missing) >= 1
    assert {a.env_var for a in snapshot.missing} <= {
        "ANTHROPIC_API_KEY",
        "OPENAI_API_KEY",
        "GOOGLE_API_KEY",
    }


def test_format_http_detail_shape_is_actionable() -> None:
    snapshot = ReadinessSnapshot(
        agents=[
            AgentReadiness(
                agent="concierge_intake",
                provider="anthropic",
                model="claude-haiku-4-5",
                env_var="ANTHROPIC_API_KEY",
                has_key=False,
            )
        ]
    )
    detail = format_http_detail(snapshot)
    assert detail["error"] == "provider_unconfigured"
    assert any(a["agent"] == "concierge_intake" for a in detail["agents"])
    assert "ANTHROPIC_API_KEY" in detail["fix"]["env"]
    assert "PUT http://localhost:8000/settings" in detail["fix"]["runtime"]
    runtime_payload = detail["fix"]["runtime"].split("-d ")[1].strip("'")
    assert json.loads(runtime_payload) == {"anthropic_api_key": "sk-..."}


def test_runtime_override_satisfies_readiness(monkeypatch: pytest.MonkeyPatch) -> None:
    """Keys injected via PUT /settings at runtime should flip ``is_ready``."""
    from app.core import readiness as readiness_module
    from app.core.runtime_overrides import RuntimeOverrideStore, RuntimeOverrides

    stripped = readiness_module.settings.model_copy(
        update={"anthropic_api_key": None, "openai_api_key": None, "google_api_key": None}
    )
    monkeypatch.setattr(readiness_module, "settings", stripped)
    assert not readiness_snapshot().is_ready

    RuntimeOverrideStore.apply(RuntimeOverrides(anthropic_api_key="sk-runtime"))
    assert readiness_snapshot().is_ready
