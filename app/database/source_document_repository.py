from __future__ import annotations

from pyoxigraph import NamedNode, Quad

from app.database.store import UnifiedStore
from app.domain.source_document import SourceDocument


class SourceDocumentRepository:
    _instance: "SourceDocumentRepository | None" = None

    def __new__(cls) -> "SourceDocumentRepository":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._store = UnifiedStore()
        return cls._instance

    def save_source_document(self, source_document: SourceDocument) -> None:
        iri = self._store.iri(f"source:{source_document.id}")
        rdf_type = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        ns = self._store

        quads = [
            Quad(iri, rdf_type, ns.predicate("SourceDocument")),
            Quad(iri, ns.predicate("payload"), UnifiedStore.string_literal(source_document.model_dump_json())),
            Quad(iri, ns.predicate("sourceSite"), UnifiedStore.string_literal(source_document.source_site)),
            Quad(iri, ns.predicate("sourceUrl"), UnifiedStore.string_literal(source_document.source_url)),
            Quad(iri, ns.predicate("queryUsed"), UnifiedStore.string_literal(source_document.query_used)),
            Quad(iri, ns.predicate("fetchedAt"), UnifiedStore.string_literal(source_document.fetched_at)),
            Quad(iri, ns.predicate("extractorName"), UnifiedStore.string_literal(source_document.extractor_name)),
            Quad(iri, ns.predicate("ingestBatchId"), UnifiedStore.string_literal(source_document.ingest_batch_id)),
            Quad(iri, ns.predicate("conversationId"), UnifiedStore.string_literal(source_document.conversation_id)),
            Quad(iri, ns.predicate("contentHash"), UnifiedStore.string_literal(source_document.content_hash)),
            Quad(iri, ns.predicate("rawText"), UnifiedStore.string_literal(source_document.raw_text)),
        ]
        if source_document.http_status is not None:
            quads.append(
                Quad(iri, ns.predicate("httpStatus"), UnifiedStore.integer_literal(source_document.http_status))
            )
        self._store.add_quads(quads)

    def source_documents_for_conversation(self, conversation_id: str) -> list[SourceDocument]:
        literal = UnifiedStore.safe_literal(conversation_id)
        query = f"""
        PREFIX : <{self._store.ns}>
        SELECT ?payload WHERE {{
            ?source a :SourceDocument ;
                    :conversationId "{literal}" ;
                    :payload ?payload .
        }}
        """
        return [SourceDocument.model_validate_json(row["payload"].value) for row in self._store.query(query)]

    def source_document_exists_by_hash(self, *, conversation_id: str, content_hash: str) -> bool:
        conv_literal = UnifiedStore.safe_literal(conversation_id)
        hash_literal = UnifiedStore.safe_literal(content_hash)
        query = f"""
        PREFIX : <{self._store.ns}>
        ASK {{
            ?source a :SourceDocument ;
                    :conversationId "{conv_literal}" ;
                    :contentHash "{hash_literal}" .
        }}
        """
        return bool(self._store.query(query))

    def source_document_by_hash(
        self, *, conversation_id: str, content_hash: str
    ) -> SourceDocument | None:
        conv_literal = UnifiedStore.safe_literal(conversation_id)
        hash_literal = UnifiedStore.safe_literal(content_hash)
        query = f"""
        PREFIX : <{self._store.ns}>
        SELECT ?payload WHERE {{
            ?source a :SourceDocument ;
                    :conversationId "{conv_literal}" ;
                    :contentHash "{hash_literal}" ;
                    :payload ?payload .
        }}
        LIMIT 1
        """
        for row in self._store.query(query):
            return SourceDocument.model_validate_json(row["payload"].value)
        return None
