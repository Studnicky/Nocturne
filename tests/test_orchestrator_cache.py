"""Orchestrator cache reuse test (task B.8).

The compiled LangGraph is expensive to build, so ``orchestrator_cache.get()``
must return the same ``NocturneOrchestrator`` instance across consecutive
calls — and release it only when ``invalidate()`` is called (e.g. from the
settings router after a runtime-override change).
"""
from __future__ import annotations

from app.services import orchestrator_cache
from app.services.orchestrator import NocturneOrchestrator


def test_get_returns_same_instance_across_calls():
    first = orchestrator_cache.get()
    second = orchestrator_cache.get()
    assert first is second, "cached orchestrator must be reused across calls"
    assert isinstance(first, NocturneOrchestrator)


def test_compiled_graph_is_reused_across_calls():
    orchestrator = orchestrator_cache.get()
    # The graph is compiled once at __init__ and stored on the instance;
    # callers must pull it from `.graph` rather than re-invoking build_graph().
    graph_one = orchestrator.graph
    graph_two = orchestrator_cache.get().graph
    assert graph_one is graph_two, "compiled LangGraph must be reused"


def test_invalidate_forces_rebuild():
    first = orchestrator_cache.get()
    orchestrator_cache.invalidate()
    second = orchestrator_cache.get()
    assert first is not second, "invalidate() must clear the cache so next get() rebuilds"
