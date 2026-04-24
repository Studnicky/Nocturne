from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field

from app.core.config import settings
from app.core.runtime_overrides import AgentOverride, RuntimeOverrideStore, RuntimeOverrides
from app.domain.strict_model import StrictModel
from app.services import orchestrator_cache


router = APIRouter()


class EffectiveSettings(StrictModel):
    default_provider: str
    model_name: str
    openai_api_key_present: bool
    anthropic_api_key_present: bool
    google_api_key_present: bool
    agent_overrides: dict[str, AgentOverride] = Field(default_factory=dict)


class SettingsUpdate(StrictModel):
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    google_api_key: str | None = None
    agents: dict[str, AgentOverride] = Field(default_factory=dict)


def _effective() -> EffectiveSettings:
    overrides = RuntimeOverrideStore.current()
    return EffectiveSettings(
        default_provider=settings.default_provider,
        model_name=settings.model_name,
        openai_api_key_present=bool(overrides.openai_api_key or settings.openai_api_key),
        anthropic_api_key_present=bool(overrides.anthropic_api_key or settings.anthropic_api_key),
        google_api_key_present=bool(overrides.google_api_key or settings.google_api_key),
        agent_overrides=dict(overrides.agents),
    )


@router.get("", response_model=EffectiveSettings)
async def get_settings() -> EffectiveSettings:
    """Return the effective settings (cold-start defaults merged with runtime overrides); keys are reported as presence flags, never echoed."""
    return _effective()


@router.put("", response_model=EffectiveSettings)
async def update_settings(payload: SettingsUpdate) -> EffectiveSettings:
    """Merge runtime overrides (per-agent provider/model and provider API keys); invalidates the orchestrator cache so the next turn rebuilds adapters."""
    RuntimeOverrideStore.apply(
        RuntimeOverrides(
            openai_api_key=payload.openai_api_key,
            anthropic_api_key=payload.anthropic_api_key,
            google_api_key=payload.google_api_key,
            agents=payload.agents,
        )
    )
    # Adapters are bound at orchestrator construction — bust the cache so the
    # next request rebuilds with fresh provider/model/key values.
    orchestrator_cache.invalidate()
    return _effective()


@router.delete("", response_model=EffectiveSettings)
async def reset_settings() -> EffectiveSettings:
    """Clear all runtime overrides (reverting to cold-start defaults) and invalidate the orchestrator cache."""
    RuntimeOverrideStore.reset()
    orchestrator_cache.invalidate()
    return _effective()
