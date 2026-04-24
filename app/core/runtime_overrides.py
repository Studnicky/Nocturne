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
    agents: dict[str, AgentOverride] = Field(default_factory=dict)


_overrides = RuntimeOverrides()


class RuntimeOverrideStore:
    """Process-global, in-memory store of runtime provider/model/key overrides.

    Overrides are mutated through ``PUT /settings`` (see
    :mod:`app.api.settings`) and consumed by :class:`LLMAdapterFactory` and
    the cost endpoint. State is intentionally ephemeral: it lives for the
    process lifetime and resets on restart or on ``DELETE /settings``.
    """

    @staticmethod
    def current() -> RuntimeOverrides:
        """Return a deep copy of the current overrides snapshot.

        Copying is deep so callers can mutate the returned structure without
        leaking state back into the store.
        """
        return _overrides.model_copy(deep=True)

    @staticmethod
    def apply(update: RuntimeOverrides) -> RuntimeOverrides:
        """Merge ``update`` over the current overrides and return the result.

        Top-level key fields (``openai_api_key``, ``anthropic_api_key``,
        ``google_api_key``) are only overwritten when the update provides a
        non-``None`` value — existing keys survive partial updates. Per-agent
        ``AgentOverride`` entries merge field-by-field: a payload specifying
        only ``model`` retains the previously-applied ``provider`` for that
        agent, and vice versa. The merged ``RuntimeOverrides`` becomes the new
        store state and is returned for the caller's inspection.
        """
        global _overrides
        merged = _overrides.model_copy(deep=True)
        if update.openai_api_key is not None:
            merged.openai_api_key = update.openai_api_key
        if update.anthropic_api_key is not None:
            merged.anthropic_api_key = update.anthropic_api_key
        if update.google_api_key is not None:
            merged.google_api_key = update.google_api_key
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
        """Clear every override — equivalent to cold-start defaults from ``Settings``."""
        global _overrides
        _overrides = RuntimeOverrides()
