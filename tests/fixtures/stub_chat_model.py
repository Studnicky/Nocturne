"""Deterministic stand-in for langchain `BaseChatModel` subclasses.

Supports both the raw-invoke path (`.invoke(messages) -> AIMessage`) and the
structured-output path (`.with_structured_output(schema, include_raw=...).invoke(...)`).
Tests prime responses before invoking; missing primes raise loudly.
"""
from __future__ import annotations

import json
from collections import defaultdict, deque
from typing import Any

from langchain_core.messages import AIMessage


_FAKE_USAGE_METADATA: dict[str, int] = {
    "input_tokens": 42,
    "output_tokens": 7,
    # langchain_core's AIMessage.usage_metadata validator requires total_tokens.
    "total_tokens": 49,
}


class _StructuredInvoker:
    """Object returned by `StubChatModel.with_structured_output(...)`.

    Holds a reference back to the parent stub so every `.invoke(...)` call pops
    from the parent's per-schema FIFO queue.
    """

    def __init__(self, parent: "StubChatModel", schema: type, include_raw: bool) -> None:
        self._parent = parent
        self._schema = schema
        self._include_raw = include_raw

    def invoke(self, messages: Any) -> Any:
        del messages  # Stub ignores actual message content.
        parsed = self._parent._pop_parsed_for_schema(self._schema)
        if not self._include_raw:
            return parsed
        raw_content = self._parent._render_raw_content(parsed)
        raw_message = AIMessage(
            content=raw_content,
            response_metadata={"model_name": self._parent.model},
            usage_metadata=dict(_FAKE_USAGE_METADATA),
        )
        return {"raw": raw_message, "parsed": parsed, "parsing_error": None}


class StubChatModel:
    """Deterministic substitute for ChatAnthropic / ChatGoogleGenerativeAI / ChatOpenAI.

    Usage:
      stub = StubChatModel()
      stub.set_structured_response(RequirementExtraction, canned)
      # inside the extractor:
      stub.with_structured_output(RequirementExtraction, include_raw=True).invoke(msgs)
    """

    model: str = "stub:deterministic"

    def __init__(self) -> None:
        self._structured_queues: dict[type, deque[Any]] = defaultdict(deque)
        self._raw: str | None = None

    # ---------- priming API ----------

    def set_structured_response(self, schema_type: type, parsed_object: Any) -> None:
        self._structured_queues[schema_type].append(parsed_object)

    def set_raw_response(self, text: str) -> None:
        self._raw = text

    # ---------- provider-discovery surface used by extractor/qualifier ----------

    def _llm_type(self) -> str:
        return "stub"

    # ---------- langchain chat-model surface ----------

    def with_structured_output(self, schema: type, include_raw: bool = False) -> _StructuredInvoker:
        return _StructuredInvoker(parent=self, schema=schema, include_raw=include_raw)

    def invoke(self, messages: Any) -> AIMessage:
        del messages
        content = self._raw if self._raw is not None else ""
        return AIMessage(
            content=content,
            response_metadata={"model_name": self.model},
            usage_metadata=dict(_FAKE_USAGE_METADATA),
        )

    # ---------- internal helpers ----------

    def _pop_parsed_for_schema(self, schema: type) -> Any:
        queue = self._structured_queues.get(schema)
        if not queue:
            raise RuntimeError(
                f"StubChatModel: no response primed for schema {schema.__name__}"
            )
        return queue.popleft()

    @staticmethod
    def _render_raw_content(parsed: Any) -> str:
        if hasattr(parsed, "model_dump_json"):
            try:
                return parsed.model_dump_json()
            except Exception:
                pass
        if hasattr(parsed, "model_dump"):
            try:
                return json.dumps(parsed.model_dump(), default=str)
            except Exception:
                pass
        try:
            return json.dumps(parsed, default=str)
        except Exception:
            return str(parsed)
