from __future__ import annotations

from app.database.activity_repository import ActivityRepository
from app.database.conversation_repository import ConversationRepository
from app.database.requirement_repository import RequirementRepository
from app.database.source_document_repository import SourceDocumentRepository
from app.database.store import UnifiedStore


class DatabaseFacade:
    """Thin facade exposing the unified store and aggregate repositories.

    Callers should go through the repository properties (conversations,
    activities, sources, requirements) for CRUD. The bare `store` property
    exists for test hooks and for the initial TTL load at startup.
    """

    _instance: "DatabaseFacade | None" = None

    def __new__(cls) -> "DatabaseFacade":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._unified = UnifiedStore()
            cls._instance._conversations = ConversationRepository()
            cls._instance._activities = ActivityRepository()
            cls._instance._sources = SourceDocumentRepository()
            cls._instance._requirements = RequirementRepository()
        return cls._instance

    # ----- infrastructure -----

    @property
    def unified(self) -> UnifiedStore:
        return self._unified

    @property
    def store(self):  # pyoxigraph.Store — direct handle
        return self._unified.store

    @store.setter
    def store(self, value) -> None:
        # Tests reset the raw store between cases. The facade and all
        # repository singletons share the UnifiedStore instance, so a single
        # swap propagates everywhere.
        self._unified.store = value

    def load_initial_data(self, ttl_path: str) -> None:
        self._unified.load_initial_data(ttl_path)

    # ----- aggregate repositories -----

    @property
    def conversations(self) -> ConversationRepository:
        return self._conversations

    @property
    def activities(self) -> ActivityRepository:
        return self._activities

    @property
    def sources(self) -> SourceDocumentRepository:
        return self._sources

    @property
    def requirements(self) -> RequirementRepository:
        return self._requirements


db = DatabaseFacade()
