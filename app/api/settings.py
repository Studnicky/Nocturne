from __future__ import annotations

from fastapi import APIRouter
from pydantic import Field

from app.core.config import settings
from app.core.runtime_overrides import AgentOverride, RuntimeOverrideStore, RuntimeOverrides
from app.domain.strict_model import StrictModel


router = APIRouter()


class EffectiveSettings(StrictModel):
    default_provider: str
    model_name: str
    ollama_base_url: str
    openai_api_key_present: bool
    anthropic_api_key_present: bool
    google_api_key_present: bool
    agent_overrides: dict[str, AgentOverride] = Field(default_factory=dict)


class SettingsUpdate(StrictModel):
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    google_api_key: str | None = None
    ollama_base_url: str | None = None
    agents: dict[str, AgentOverride] = Field(default_factory=dict)


def _effective() -> EffectiveSettings:
    overrides = RuntimeOverrideStore.current()
    return EffectiveSettings(
        default_provider=settings.default_provider,
        model_name=settings.model_name,
        ollama_base_url=overrides.ollama_base_url or settings.ollama_base_url,
        openai_api_key_present=bool(overrides.openai_api_key or settings.openai_api_key),
        anthropic_api_key_present=bool(overrides.anthropic_api_key or settings.anthropic_api_key),
        google_api_key_present=bool(overrides.google_api_key or settings.google_api_key),
        agent_overrides=dict(overrides.agents),
    )


@router.get("", response_model=EffectiveSettings)
async def get_settings() -> EffectiveSettings:
    return _effective()


@router.put("", response_model=EffectiveSettings)
async def update_settings(payload: SettingsUpdate) -> EffectiveSettings:
    RuntimeOverrideStore.apply(
        RuntimeOverrides(
            openai_api_key=payload.openai_api_key,
            anthropic_api_key=payload.anthropic_api_key,
            google_api_key=payload.google_api_key,
            ollama_base_url=payload.ollama_base_url,
            agents=payload.agents,
        )
    )
    return _effective()


@router.delete("", response_model=EffectiveSettings)
async def reset_settings() -> EffectiveSettings:
    RuntimeOverrideStore.reset()
    return _effective()
