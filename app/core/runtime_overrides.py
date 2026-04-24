from __future__ import annotations

from pydantic import Field

from app.domain.strict_model import StrictModel


class AgentOverride(StrictModel):
    provider: str | None = None
    model: str | None = None


class RuntimeOverrides(StrictModel):
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None
    google_api_key: str | None = None
    ollama_base_url: str | None = None
    agents: dict[str, AgentOverride] = Field(default_factory=dict)


_overrides = RuntimeOverrides()


class RuntimeOverrideStore:
    @staticmethod
    def current() -> RuntimeOverrides:
        return _overrides.model_copy(deep=True)

    @staticmethod
    def apply(update: RuntimeOverrides) -> RuntimeOverrides:
        global _overrides
        merged = _overrides.model_copy(deep=True)
        if update.openai_api_key is not None:
            merged.openai_api_key = update.openai_api_key
        if update.anthropic_api_key is not None:
            merged.anthropic_api_key = update.anthropic_api_key
        if update.google_api_key is not None:
            merged.google_api_key = update.google_api_key
        if update.ollama_base_url is not None:
            merged.ollama_base_url = update.ollama_base_url
        for agent_name, override in update.agents.items():
            current = merged.agents.get(agent_name, AgentOverride())
            merged.agents[agent_name] = AgentOverride(
                provider=override.provider if override.provider is not None else current.provider,
                model=override.model if override.model is not None else current.model,
            )
        _overrides = merged
        return merged

    @staticmethod
    def reset() -> None:
        global _overrides
        _overrides = RuntimeOverrides()
