from __future__ import annotations

import pyoxigraph
import pytest

from app.core.runtime_overrides import RuntimeOverrideStore
from app.database.manager import db


@pytest.fixture(autouse=True)
def reset_store_and_overrides():
    db.store = pyoxigraph.Store()
    RuntimeOverrideStore.reset()
    yield
    db.store = pyoxigraph.Store()
    RuntimeOverrideStore.reset()
