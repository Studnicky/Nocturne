from __future__ import annotations

import pyoxigraph
import pytest

from app.core.runtime_overrides import RuntimeOverrideStore
from app.database.manager import db
from app.services import orchestrator_cache


@pytest.fixture(autouse=True)
def reset_store_and_overrides():
    db.store = pyoxigraph.Store()
    RuntimeOverrideStore.reset()
    orchestrator_cache.invalidate()
    yield
    db.store = pyoxigraph.Store()
    RuntimeOverrideStore.reset()
    orchestrator_cache.invalidate()
