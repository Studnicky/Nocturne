from __future__ import annotations

import uuid
from datetime import UTC, datetime

from pyoxigraph import NamedNode, Quad

from app.database.store import UnifiedStore
from app.domain.agent_role import AgentRole
from app.domain.agent_usage import AgentUsage
from app.domain.conversation import Conversation
from app.domain.conversation_usage import ConversationUsage
from app.domain.message import Message
from app.domain.trip_state import TripState


class ConversationRepository:
    """Owns conversation, message, token-usage, and conversation-level wipes."""

    _instance: "ConversationRepository | None" = None

    def __new__(cls) -> "ConversationRepository":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._store = UnifiedStore()
        return cls._instance

    @property
    def store(self) -> UnifiedStore:
        return self._store

    # ----- conversation -----

    def create_conversation(self, conversation_id: str) -> None:
        conv_iri = self._conv_iri(conversation_id)
        rdf_type = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        self._store.add_quads([
            Quad(conv_iri, rdf_type, self._store.predicate("Conversation")),
            Quad(conv_iri, self._store.predicate("createdAt"), UnifiedStore.string_literal(self._utc_now_iso())),
            Quad(conv_iri, self._store.predicate("state"), UnifiedStore.string_literal(TripState().model_dump_json())),
        ])

    def conversation_exists(self, conversation_id: str) -> bool:
        query = f"""
        PREFIX : <{self._store.ns}>
        ASK {{
            <{self._store.base}conv:{conversation_id}> a :Conversation .
        }}
        """
        return bool(self._store.query(query))

    def save_message(self, conversation_id: str, message: Message) -> None:
        message_id = str(uuid.uuid4())
        msg_iri = self._store.iri(f"msg:{message_id}")
        conv_iri = self._conv_iri(conversation_id)
        rdf_type = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        agent_value = message.agent.value if message.agent else "none"
        quads = [
            Quad(msg_iri, rdf_type, self._store.predicate("Message")),
            Quad(msg_iri, self._store.predicate("role"), UnifiedStore.string_literal(message.role)),
            Quad(msg_iri, self._store.predicate("content"), UnifiedStore.string_literal(message.content)),
            Quad(msg_iri, self._store.predicate("agent"), UnifiedStore.string_literal(agent_value)),
            Quad(msg_iri, self._store.predicate("createdAt"), UnifiedStore.string_literal(self._utc_now_iso())),
            Quad(conv_iri, self._store.predicate("hasMessage"), msg_iri),
        ]
        self._store.add_quads(quads)

    def update_state(self, conversation_id: str, state: TripState) -> None:
        # DELETE-then-INSERT pattern is simplest as one SPARQL statement — the
        # delete half makes this a non-additive op and SPARQL WHERE chains the
        # two reliably under a single transaction.
        state_json = UnifiedStore.safe_literal(state.model_dump_json())
        update = f"""
        PREFIX : <{self._store.ns}>
        DELETE {{ <{self._store.base}conv:{conversation_id}> :state ?state }}
        INSERT {{ <{self._store.base}conv:{conversation_id}> :state "{state_json}" }}
        WHERE  {{ <{self._store.base}conv:{conversation_id}> :state ?state }}
        """
        self._store.update(update)

    def get_conversation(self, conversation_id: str) -> Conversation | None:
        query = f"""
        PREFIX : <{self._store.ns}>
        SELECT ?state WHERE {{
            <{self._store.base}conv:{conversation_id}> :state ?state .
        }}
        """
        results = list(self._store.query(query))
        if not results:
            return None

        state_json = results[0]["state"].value
        message_query = f"""
        PREFIX : <{self._store.ns}>
        SELECT ?role ?content ?agent ?createdAt WHERE {{
            <{self._store.base}conv:{conversation_id}> :hasMessage ?message .
            ?message :role ?role ;
                     :content ?content ;
                     :agent ?agent ;
                     :createdAt ?createdAt .
        }}
        """
        raw_messages = sorted(list(self._store.query(message_query)), key=lambda row: row["createdAt"].value)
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

    # ----- usage -----

    def track_usage(
        self,
        *,
        conversation_id: str,
        agent: AgentRole,
        input_tokens: int,
        output_tokens: int,
    ) -> None:
        """Persist one token-usage record tied to a conversation.

        Writes a ``:TokenUsage`` node with ``:agentName``, ``:inputTokens``,
        ``:outputTokens`` plus a ``:hasUsage`` edge from the conversation IRI.
        Multiple calls per agent per conversation accumulate — ``get_usage``
        sums them on read."""
        usage_id = str(uuid.uuid4())
        usage_iri = self._store.iri(f"usage:{usage_id}")
        conv_iri = self._conv_iri(conversation_id)
        rdf_type = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        quads = [
            Quad(usage_iri, rdf_type, self._store.predicate("TokenUsage")),
            Quad(usage_iri, self._store.predicate("agentName"), UnifiedStore.string_literal(agent.value)),
            Quad(usage_iri, self._store.predicate("inputTokens"), UnifiedStore.integer_literal(input_tokens)),
            Quad(usage_iri, self._store.predicate("outputTokens"), UnifiedStore.integer_literal(output_tokens)),
            Quad(conv_iri, self._store.predicate("hasUsage"), usage_iri),
        ]
        self._store.add_quads(quads)

    def get_usage(self, conversation_id: str) -> ConversationUsage | None:
        if not self.conversation_exists(conversation_id):
            return None

        query = f"""
        PREFIX : <{self._store.ns}>
        SELECT ?agent ?inputTokens ?outputTokens WHERE {{
            <{self._store.base}conv:{conversation_id}> :hasUsage ?usage .
            ?usage :agentName ?agent ;
                   :inputTokens ?inputTokens ;
                   :outputTokens ?outputTokens .
        }}
        """
        usage_map: dict[str, AgentUsage] = {}
        for row in self._store.query(query):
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

    # ----- wipe -----

    def wipe_conversation(self, conversation_id: str) -> None:
        literal = UnifiedStore.safe_literal(conversation_id)
        ns = self._store.ns
        base = self._store.base
        queries = [
            # domain entities tagged with :conversationId (activities, sources, requirements)
            f"""
            PREFIX : <{ns}>
            DELETE {{ ?node ?p ?o }}
            WHERE {{ ?node :conversationId "{literal}" ; ?p ?o }}
            """,
            # messages linked via :hasMessage
            f"""
            PREFIX : <{ns}>
            DELETE {{ ?message ?p ?o }}
            WHERE {{ <{base}conv:{conversation_id}> :hasMessage ?message . ?message ?p ?o }}
            """,
            # usage records linked via :hasUsage
            f"""
            PREFIX : <{ns}>
            DELETE {{ ?usage ?p ?o }}
            WHERE {{ <{base}conv:{conversation_id}> :hasUsage ?usage . ?usage ?p ?o }}
            """,
            # the conversation node itself (messages links + state)
            f"""
            PREFIX : <{ns}>
            DELETE {{ <{base}conv:{conversation_id}> ?p ?o }}
            WHERE  {{ <{base}conv:{conversation_id}> ?p ?o }}
            """,
        ]
        for update in queries:
            self._store.update(update)

    # ----- private -----

    def _conv_iri(self, conversation_id: str) -> NamedNode:
        return self._store.iri(f"conv:{conversation_id}")

    @staticmethod
    def _utc_now_iso() -> str:
        return datetime.now(UTC).isoformat()
