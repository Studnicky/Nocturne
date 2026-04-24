from __future__ import annotations

from pyoxigraph import NamedNode, Quad

from app.database.store import UnifiedStore
from app.domain.requirement_entity import RequirementEntity


class RequirementRepository:
    _instance: "RequirementRepository | None" = None

    def __new__(cls) -> "RequirementRepository":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._store = UnifiedStore()
        return cls._instance

    def save_requirement_entity(self, requirement: RequirementEntity) -> None:
        iri = self._store.iri(f"requirement:{requirement.id}")
        rdf_type = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        ns = self._store
        quads = [
            Quad(iri, rdf_type, ns.predicate("Requirement")),
            Quad(iri, ns.predicate("payload"), UnifiedStore.string_literal(requirement.model_dump_json())),
            Quad(iri, ns.predicate("conversationId"), UnifiedStore.string_literal(requirement.conversation_id)),
            Quad(iri, ns.predicate("requirementType"), UnifiedStore.string_literal(requirement.requirement_type)),
            Quad(iri, ns.predicate("requirementRelation"), UnifiedStore.string_literal(requirement.relation.value)),
            Quad(iri, ns.predicate("normalizedValue"), UnifiedStore.string_literal(requirement.normalized_value)),
            Quad(iri, ns.predicate("sourceText"), UnifiedStore.string_literal(requirement.source_text)),
        ]
        self._store.add_quads(quads)

    def requirements_for_conversation(self, conversation_id: str) -> list[RequirementEntity]:
        literal = UnifiedStore.safe_literal(conversation_id)
        query = f"""
        PREFIX : <{self._store.ns}>
        SELECT ?payload WHERE {{
            ?requirement a :Requirement ;
                         :conversationId "{literal}" ;
                         :payload ?payload .
        }}
        """
        return [RequirementEntity.model_validate_json(row["payload"].value) for row in self._store.query(query)]
