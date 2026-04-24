from __future__ import annotations

from functools import lru_cache

from app.core.config import settings
from app.services.orchestrator import NocturneOrchestrator


@lru_cache(maxsize=1)
def _build_orchestrator() -> NocturneOrchestrator:
    """Construct the singleton NocturneOrchestrator.

    LangGraph compilation (scout subgraphs + parent graph) is expensive, so
    we do it once per process. Runtime-override changes (PUT/DELETE /settings)
    call :func:`invalidate` to force the next request to rebuild with the
    fresh override snapshot.
    """
    return NocturneOrchestrator(settings.config_path)


def get() -> NocturneOrchestrator:
    """Return the cached orchestrator, building it on first access."""
    return _build_orchestrator()


def invalidate() -> None:
    """Clear the cached orchestrator so the next :func:`get` rebuilds it.

    Called from the settings router whenever runtime overrides change —
    adapters are bound at ``NocturneOrchestrator.__init__`` time, so a stale
    cache would keep serving requests with the old provider/model/key.
    """
    _build_orchestrator.cache_clear()
