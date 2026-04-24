from __future__ import annotations

import os
import uuid
from datetime import UTC, datetime

import pyoxigraph

from app.core.config import settings
from app.domain.activity import Activity
from app.domain.agent_role import AgentRole
from app.domain.agent_usage import AgentUsage
from app.domain.conversation import Conversation
from app.domain.conversation_usage import ConversationUsage
from app.domain.message import Message
from app.domain.requirement_entity import RequirementEntity
from app.domain.source_document import SourceDocument
from app.domain.trip_state import TripState


class UnifiedStore:
    _instance: "UnifiedStore | None" = None

    def __new__(cls) -> "UnifiedStore":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance.store = _open_store(settings.oxigraph_path)
            cls._instance.ns = "http://ontology.city-explorer.org/"
            cls._instance.base = "urn:nocturne:"
        return cls._instance

    def load_initial_data(self, ttl_path: str) -> None:
        if ttl_path and os.path.exists(ttl_path):
            with open(ttl_path, "rb") as ttl_file:
                self.store.load(ttl_file, pyoxigraph.RdfFormat.TURTLE, base_iri="http://example.org/")

    def create_conversation(self, conversation_id: str) -> None:
        state_str = self._escape_literal(TripState().model_dump_json())
        created_at = self._escape_literal(_utc_now_iso())
        update = f"""
        PREFIX : <{self.ns}>
        INSERT DATA {{
            <{self.base}conv:{conversation_id}> a :Conversation ;
                :createdAt "{created_at}" ;
                :state "{state_str}" .
        }}
        """
        self.store.update(update)

    def conversation_exists(self, conversation_id: str) -> bool:
        query = f"""
        PREFIX : <{self.ns}>
        ASK {{
            <{self.base}conv:{conversation_id}> a :Conversation .
        }}
        """
        return bool(self.store.query(query))

    def save_message(self, conversation_id: str, message: Message) -> None:
        message_id = str(uuid.uuid4())
        created_at = self._escape_literal(_utc_now_iso())
        content = self._escape_literal(message.content)
        agent_value = self._escape_literal(message.agent.value if message.agent else "none")
        update = f"""
        PREFIX : <{self.ns}>
        INSERT DATA {{
            <{self.base}msg:{message_id}> a :Message ;
                :role "{message.role}" ;
                :content "{content}" ;
                :agent "{agent_value}" ;
                :createdAt "{created_at}" .
            <{self.base}conv:{conversation_id}> :hasMessage <{self.base}msg:{message_id}> .
        }}
        """
        self.store.update(update)

    def update_state(self, conversation_id: str, state: TripState) -> None:
        state_json = self._escape_literal(state.model_dump_json())
        update = f"""
        PREFIX : <{self.ns}>
        DELETE {{ <{self.base}conv:{conversation_id}> :state ?state }}
        INSERT {{ <{self.base}conv:{conversation_id}> :state "{state_json}" }}
        WHERE  {{ <{self.base}conv:{conversation_id}> :state ?state }}
        """
        self.store.update(update)

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        query = f"""
        PREFIX : <{self.ns}>
        SELECT ?state WHERE {{
            <{self.base}conv:{conversation_id}> :state ?state .
        }}
        """
        results = list(self.store.query(query))
        if not results:
            return None

        state_json = results[0]["state"].value
        message_query = f"""
        PREFIX : <{self.ns}>
        SELECT ?role ?content ?agent ?createdAt WHERE {{
            <{self.base}conv:{conversation_id}> :hasMessage ?message .
            ?message :role ?role ;
                     :content ?content ;
                     :agent ?agent ;
                     :createdAt ?createdAt .
        }}
        """
        raw_messages = sorted(list(self.store.query(message_query)), key=lambda row: row["createdAt"].value)
        history = [
            Message(
                role=row["role"].value,
                content=row["content"].value,
                agent=None if row["agent"].value == "none" else AgentRole(row["agent"].value),
            )
            for row in raw_messages
        ]
        return Conversation(
            id=conversation_id,
            history=history,
            state=TripState.model_validate_json(state_json),
        )

    def track_usage(self, conversation_id: str, agent: AgentRole, input_tokens: int, output_tokens: int) -> None:
        usage_id = str(uuid.uuid4())
        update = f"""
        PREFIX : <{self.ns}>
        INSERT DATA {{
            <{self.base}usage:{usage_id}> a :TokenUsage ;
                :agentName "{agent.value}" ;
                :inputTokens {input_tokens} ;
                :outputTokens {output_tokens} .
            <{self.base}conv:{conversation_id}> :hasUsage <{self.base}usage:{usage_id}> .
        }}
        """
        self.store.update(update)

    def get_usage(self, conversation_id: str) -> ConversationUsage | None:
        if not self.conversation_exists(conversation_id):
            return None

        query = f"""
        PREFIX : <{self.ns}>
        SELECT ?agent ?inputTokens ?outputTokens WHERE {{
            <{self.base}conv:{conversation_id}> :hasUsage ?usage .
            ?usage :agentName ?agent ;
                   :inputTokens ?inputTokens ;
                   :outputTokens ?outputTokens .
        }}
        """
        usage_map: dict[str, AgentUsage] = {}
        for row in self.store.query(query):
            agent_name = row["agent"].value
            current = usage_map.get(agent_name)
            if current is None:
                current = AgentUsage(agent=AgentRole(agent_name))
                usage_map[agent_name] = current
            current.input_tokens += int(row["inputTokens"].value)
            current.output_tokens += int(row["outputTokens"].value)

        return ConversationUsage(
            conversation_id=conversation_id,
            agents=sorted(usage_map.values(), key=lambda usage: usage.agent.value),
        )

    def save_source_document(self, source_document: SourceDocument) -> None:
        payload = self._escape_literal(source_document.model_dump_json())
        http_status_triple = (
            f':httpStatus {source_document.http_status} ;' if source_document.http_status is not None else ""
        )
        update = f"""
        PREFIX : <{self.ns}>
        INSERT DATA {{
            <{self.base}source:{source_document.id}> a :SourceDocument ;
                :payload "{payload}" ;
                :sourceSite "{self._escape_literal(source_document.source_site)}" ;
                :sourceUrl "{self._escape_literal(source_document.source_url)}" ;
                :queryUsed "{self._escape_literal(source_document.query_used)}" ;
                :fetchedAt "{self._escape_literal(source_document.fetched_at)}" ;
                :extractorName "{self._escape_literal(source_document.extractor_name)}" ;
                :ingestBatchId "{self._escape_literal(source_document.ingest_batch_id)}" ;
                :conversationId "{self._escape_literal(source_document.conversation_id)}" ;
                :contentHash "{self._escape_literal(source_document.content_hash)}" ;
                {http_status_triple}
                :rawText "{self._escape_literal(source_document.raw_text)}" .
        }}
        """
        self.store.update(update)

    def source_document_exists_by_hash(self, *, conversation_id: str, content_hash: str) -> bool:
        query = f"""
        PREFIX : <{self.ns}>
        ASK {{
            ?source a :SourceDocument ;
                    :conversationId "{self._escape_literal(conversation_id)}" ;
                    :contentHash "{self._escape_literal(content_hash)}" .
        }}
        """
        return bool(self.store.query(query))

    def source_document_by_hash(self, *, conversation_id: str, content_hash: str) -> SourceDocument | None:
        query = f"""
        PREFIX : <{self.ns}>
        SELECT ?payload WHERE {{
            ?source a :SourceDocument ;
                    :conversationId "{self._escape_literal(conversation_id)}" ;
                    :contentHash "{self._escape_literal(content_hash)}" ;
                    :payload ?payload .
        }}
        LIMIT 1
        """
        for row in self.store.query(query):
            return SourceDocument.model_validate_json(row["payload"].value)
        return None

    def save_requirement_entity(self, requirement: RequirementEntity) -> None:
        payload = self._escape_literal(requirement.model_dump_json())
        update = f"""
        PREFIX : <{self.ns}>
        INSERT DATA {{
            <{self.base}requirement:{requirement.id}> a :Requirement ;
                :payload "{payload}" ;
                :conversationId "{self._escape_literal(requirement.conversation_id)}" ;
                :requirementType "{self._escape_literal(requirement.requirement_type)}" ;
                :requirementRelation "{self._escape_literal(requirement.relation.value)}" ;
                :normalizedValue "{self._escape_literal(requirement.normalized_value)}" ;
                :sourceText "{self._escape_literal(requirement.source_text)}" .
        }}
        """
        self.store.update(update)

    def save_activity(self, activity: Activity) -> None:
        payload = self._escape_literal(activity.model_dump_json())
        daypart_triples = "".join(
            f'<{self.base}activity:{activity.id}> :daypart "{self._escape_literal(daypart)}" . '
            for daypart in activity.dayparts
        )
        interest_triples = "".join(
            f'<{self.base}activity:{activity.id}> :interestTag "{self._escape_literal(tag)}" . '
            for tag in activity.interest_tags
        )
        accessibility_triples = "".join(
            f'<{self.base}activity:{activity.id}> :accessibilityTag "{self._escape_literal(tag)}" . '
            for tag in activity.accessibility_tags
        )
        provenance_triples = "".join(
            f'<{self.base}activity:{activity.id}> :derivedFrom <{self.base}source:{source_id}> . '
            for source_id in activity.source_document_ids
        )
        family_friendly_value = self._sparql_boolean(activity.family_friendly)
        alcohol_served_value = self._sparql_boolean(activity.alcohol_served)
        optional_triples = _optional_activity_triples(self.base, activity, self._escape_literal)
        update = f"""
        PREFIX : <{self.ns}>
        INSERT DATA {{
            <{self.base}activity:{activity.id}> a :Activity ;
                :payload "{payload}" ;
                :conversationId "{self._escape_literal(activity.conversation_id)}" ;
                :ingestBatchId "{self._escape_literal(activity.ingest_batch_id)}" ;
                :city "{self._escape_literal(activity.city)}" ;
                :area "{self._escape_literal(activity.area)}" ;
                :category "{self._escape_literal(activity.category)}" ;
                :date "{self._escape_literal(activity.date)}" ;
                :ageMin {activity.age_min} ;
                :alcoholServed {alcohol_served_value} ;
                :familyFriendly {family_friendly_value} .
            {daypart_triples}
            {interest_triples}
            {accessibility_triples}
            {provenance_triples}
            {_cost_triples(self.base, activity)}
            {optional_triples}
        }}
        """
        self.store.update(update)

    def query_activities(
        self,
        *,
        ingest_batch_id: str,
        city_or_area: str | None,
        visit_window: str | None,
        budget_max_amount: float | None,
        age: int | None,
        dayparts: list[str],
        interests: list[str],
        family_friendly: bool | None,
        accessibility_tags: list[str],
        hard_excludes: list[str],
    ) -> list[Activity]:
        # :date is a HARD requirement — no date, no result.
        clauses = [
            f'?activity a :Activity ; :payload ?payload ; :ingestBatchId "{self._escape_literal(ingest_batch_id)}" ; :date ?date .',
        ]
        filters: list[str] = []

        if visit_window:
            filters.append(
                f'FILTER(CONTAINS(LCASE(STR(?date)), "{self._escape_literal(visit_window.lower())}"))'
            )

        if city_or_area:
            clauses.append('?activity :city ?city .')
            filters.append(f'FILTER(CONTAINS(LCASE(STR(?city)), "{self._escape_literal(city_or_area.lower())}"))')

        if budget_max_amount is not None:
            clauses.append("?activity :estimatedCostMax ?estimatedCostMax .")
            filters.append(f"FILTER(?estimatedCostMax <= {budget_max_amount})")

        if age is not None:
            clauses.append("?activity :ageMin ?ageMin .")
            filters.append(f"FILTER(?ageMin <= {age})")

        if family_friendly is True:
            clauses.append("?activity :familyFriendly true .")

        if dayparts:
            clauses.append("?activity :daypart ?daypart .")
            filters.append(f"FILTER(LCASE(STR(?daypart)) IN ({_string_list(dayparts)}))")

        if interests:
            clauses.append("?activity :interestTag ?interestTag .")
            filters.append(f"FILTER(LCASE(STR(?interestTag)) IN ({_string_list(interests)}))")

        if accessibility_tags:
            clauses.append("?activity :accessibilityTag ?accessibilityTag .")
            filters.append(f"FILTER(LCASE(STR(?accessibilityTag)) IN ({_string_list(accessibility_tags)}))")

        for term in hard_excludes:
            filters.append(self._structural_exclude_filter(term))

        query = f"""
        PREFIX : <{self.ns}>
        SELECT DISTINCT ?payload WHERE {{
            {' '.join(clauses)}
            {' '.join(filters)}
        }}
        """
        return [Activity.model_validate_json(row["payload"].value) for row in self.store.query(query)]

    def requirements_for_conversation(self, conversation_id: str) -> list[RequirementEntity]:
        query = f"""
        PREFIX : <{self.ns}>
        SELECT ?payload WHERE {{
            ?requirement a :Requirement ;
                         :conversationId "{self._escape_literal(conversation_id)}" ;
                         :payload ?payload .
        }}
        """
        return [RequirementEntity.model_validate_json(row["payload"].value) for row in self.store.query(query)]

    def wipe_conversation(self, conversation_id: str) -> None:
        literal = self._escape_literal(conversation_id)
        queries = [
            # domain entities tagged with :conversationId (activities, sources, requirements)
            f"""
            PREFIX : <{self.ns}>
            DELETE {{ ?node ?p ?o }}
            WHERE {{ ?node :conversationId "{literal}" ; ?p ?o }}
            """,
            # messages linked via :hasMessage
            f"""
            PREFIX : <{self.ns}>
            DELETE {{ ?message ?p ?o }}
            WHERE {{ <{self.base}conv:{conversation_id}> :hasMessage ?message . ?message ?p ?o }}
            """,
            # usage records linked via :hasUsage
            f"""
            PREFIX : <{self.ns}>
            DELETE {{ ?usage ?p ?o }}
            WHERE {{ <{self.base}conv:{conversation_id}> :hasUsage ?usage . ?usage ?p ?o }}
            """,
            # the conversation node itself (messages links + state)
            f"""
            PREFIX : <{self.ns}>
            DELETE {{ <{self.base}conv:{conversation_id}> ?p ?o }}
            WHERE  {{ <{self.base}conv:{conversation_id}> ?p ?o }}
            """,
        ]
        for update in queries:
            self.store.update(update)

    def activities_for_conversation(self, conversation_id: str) -> list[Activity]:
        query = f"""
        PREFIX : <{self.ns}>
        SELECT ?payload WHERE {{
            ?activity a :Activity ;
                      :conversationId "{self._escape_literal(conversation_id)}" ;
                      :payload ?payload .
        }}
        """
        return [Activity.model_validate_json(row["payload"].value) for row in self.store.query(query)]

    def source_documents_for_conversation(self, conversation_id: str) -> list[SourceDocument]:
        query = f"""
        PREFIX : <{self.ns}>
        SELECT ?payload WHERE {{
            ?source a :SourceDocument ;
                    :conversationId "{self._escape_literal(conversation_id)}" ;
                    :payload ?payload .
        }}
        """
        return [SourceDocument.model_validate_json(row["payload"].value) for row in self.store.query(query)]

    def delete_conversation_graph(self, conversation_id: str) -> None:
        literal = self._escape_literal(conversation_id)
        update = f"""
        PREFIX : <{self.ns}>
        DELETE {{ ?node ?p ?o }}
        WHERE {{
            ?node :conversationId "{literal}" ;
                  ?p ?o .
        }}
        """
        self.store.update(update)

    def _escape_literal(self, value: str) -> str:
        return value.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n")

    def _structural_exclude_filter(self, term: str) -> str:
        lowered = self._escape_literal(term.lower())
        return (
            f'FILTER NOT EXISTS {{ ?activity :category ?excludedCategory . '
            f'FILTER(LCASE(STR(?excludedCategory)) = "{lowered}") }} '
            f'FILTER NOT EXISTS {{ ?activity :interestTag ?excludedInterest . '
            f'FILTER(LCASE(STR(?excludedInterest)) = "{lowered}") }} '
            f'FILTER NOT EXISTS {{ ?activity :accessibilityTag ?excludedAccess . '
            f'FILTER(LCASE(STR(?excludedAccess)) = "{lowered}") }}'
        )

    def _sparql_boolean(self, value: bool | None) -> str:
        if value is None:
            return "false"
        return "true" if value else "false"


def _utc_now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _string_list(values: list[str]) -> str:
    lowered = [value.lower() for value in values]
    escaped = [f'"{_escape_string_value(value)}"' for value in lowered]
    return ", ".join(escaped)


def _cost_triples(base: str, activity: Activity) -> str:
    triples: list[str] = []
    if activity.estimated_cost_min is not None:
        triples.append(f"<{base}activity:{activity.id}> :estimatedCostMin {activity.estimated_cost_min} .")
    if activity.estimated_cost_max is not None:
        triples.append(f"<{base}activity:{activity.id}> :estimatedCostMax {activity.estimated_cost_max} .")
    if activity.cost_currency:
        triples.append(f'<{base}activity:{activity.id}> :costCurrency "{_escape_string_value(activity.cost_currency)}" .')
    return " ".join(triples)


def _optional_activity_triples(base: str, activity: Activity, escape) -> str:
    """Emit triples only for populated optional fields so SPARQL can gate on them.
    :date is NOT optional — it is written in the main INSERT block as a hard field."""
    iri = f"<{base}activity:{activity.id}>"
    triples: list[str] = []
    if activity.start_time:
        triples.append(f'{iri} :startTime "{escape(activity.start_time)}" .')
    if activity.end_time:
        triples.append(f'{iri} :endTime "{escape(activity.end_time)}" .')
    if activity.indoor_outdoor:
        triples.append(f'{iri} :indoorOutdoor "{escape(activity.indoor_outdoor.lower())}" .')
    if activity.lat is not None:
        triples.append(f"{iri} :lat {activity.lat} .")
    if activity.lon is not None:
        triples.append(f"{iri} :lon {activity.lon} .")
    return " ".join(triples)


def _escape_string_value(value: str) -> str:
    return value.replace("\\", "\\\\").replace('"', '\\"')


def _open_store(path: str) -> pyoxigraph.Store:
    if path:
        os.makedirs(path, exist_ok=True)
        return pyoxigraph.Store(path=path)
    return pyoxigraph.Store()


db = UnifiedStore()
