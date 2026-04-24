"""Config-readiness introspection for the LLM provider path.

A fresh install often boots with no provider API key configured — we do not
want the service to refuse to start, because operators frequently want to
inject keys at runtime via ``PUT /settings`` rather than through ``.env``.
But we also do not want the first turn to surface as a raw provider SDK
``AuthenticationError`` wrapped in a generic 500. This module resolves the
effective ``(provider, model, key)`` triple for every agent defined in
``agents_config.yaml`` (merging ``RuntimeOverrideStore`` atop ``Settings``)
and returns a structured readiness verdict so callers — the HTTP layer and
startup banner — can produce actionable messages.

See :func:`readiness_snapshot` for the machine-readable view and
:func:`format_http_detail` for the HTTP error body.
"""
from __future__ import annotations

from dataclasses import dataclass, field
from pathlib import Path

import yaml

from app.core.config import settings
from app.core.runtime_overrides import RuntimeOverrideStore


_PROVIDER_TO_ENV: dict[str, str] = {
    "anthropic": "ANTHROPIC_API_KEY",
    "openai": "OPENAI_API_KEY",
    "gemini": "GOOGLE_API_KEY",
    "google": "GOOGLE_API_KEY",
}

_PROVIDER_TO_SETTINGS_FIELD: dict[str, str] = {
    "anthropic": "anthropic_api_key",
    "openai": "openai_api_key",
    "gemini": "google_api_key",
    "google": "google_api_key",
}


@dataclass
class AgentReadiness:
    """Resolved provider/model/key status for a single configured agent."""

    agent: str
    provider: str
    model: str
    env_var: str
    has_key: bool


@dataclass
class ReadinessSnapshot:
    """Full readiness picture across all agents in the loaded config."""

    agents: list[AgentReadiness] = field(default_factory=list)

    @property
    def is_ready(self) -> bool:
        """True when every agent has a resolvable key for its chosen provider."""
        return all(a.has_key for a in self.agents)

    @property
    def missing(self) -> list[AgentReadiness]:
        """Agents that cannot currently be dispatched — one entry per agent."""
        return [a for a in self.agents if not a.has_key]


def readiness_snapshot(config_path: str | None = None) -> ReadinessSnapshot:
    """Inspect ``agents_config.yaml`` + overrides + settings, return the snapshot.

    Resolution order mirrors :class:`LLMAdapterFactory`: per-agent runtime
    override wins over the YAML, and key lookup walks runtime overrides
    before falling back to :class:`Settings`.
    """
    path = Path(config_path or settings.config_path)
    if not path.exists():
        return ReadinessSnapshot(agents=[])
    config = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    agents_config = config.get("agents", {}) or {}
    overrides = RuntimeOverrideStore.current()
    snapshot = ReadinessSnapshot()
    for agent_name, agent_config in agents_config.items():
        override = overrides.agents.get(agent_name)
        provider = (
            (override.provider if override and override.provider else None)
            or agent_config.get("provider")
            or settings.default_provider
            or "anthropic"
        ).lower()
        model = (
            (override.model if override and override.model else None)
            or agent_config.get("model")
            or settings.model_name
        )
        env_var = _PROVIDER_TO_ENV.get(provider, "")
        has_key = _resolve_key_present(provider=provider, overrides=overrides)
        snapshot.agents.append(
            AgentReadiness(
                agent=agent_name,
                provider=provider,
                model=model,
                env_var=env_var,
                has_key=has_key,
            )
        )
    return snapshot


def format_http_detail(snapshot: ReadinessSnapshot) -> dict:
    """Render a 503 body describing what is missing and how to remediate.

    Payload shape:
        {
          "error": "provider_unconfigured",
          "message": "...",
          "agents": [{agent, provider, model, env_var}, ...],
          "fix": {
            "env": "export ANTHROPIC_API_KEY=... && restart",
            "runtime": "curl -X PUT http://localhost:8000/settings -d '...'"
          }
        }
    """
    missing = snapshot.missing
    env_vars = sorted({a.env_var for a in missing if a.env_var})
    runtime_payload = {
        field: "sk-..."
        for field in sorted(
            {_PROVIDER_TO_SETTINGS_FIELD.get(a.provider, "") for a in missing}
        )
        if field
    }
    runtime_curl = (
        "curl -X PUT http://localhost:8000/settings "
        "-H 'Content-Type: application/json' "
        f"-d '{_compact_json(runtime_payload)}'"
    )
    env_hint = " && ".join(f"export {var}=..." for var in env_vars) + " && restart"
    return {
        "error": "provider_unconfigured",
        "message": (
            "One or more agents have no API key available for their configured "
            "provider. The service boots without keys on purpose so you can "
            "inject them at runtime, but a turn cannot be dispatched until at "
            "least the agents listed below have a key."
        ),
        "agents": [
            {
                "agent": a.agent,
                "provider": a.provider,
                "model": a.model,
                "env_var": a.env_var,
            }
            for a in missing
        ],
        "fix": {
            "env": env_hint,
            "runtime": runtime_curl,
        },
    }


def _resolve_key_present(*, provider: str, overrides) -> bool:
    field_name = _PROVIDER_TO_SETTINGS_FIELD.get(provider)
    if field_name is None:
        return False
    override_value = getattr(overrides, field_name, None)
    if override_value:
        return True
    settings_value = getattr(settings, field_name, None)
    return bool(settings_value)


def _compact_json(payload: dict) -> str:
    import json

    return json.dumps(payload, separators=(",", ":"))
