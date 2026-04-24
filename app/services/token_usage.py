from __future__ import annotations

from typing import Any

from app.database.manager import db
from app.domain.agent_role import AgentRole


def record_agent_usage(
    *,
    conversation_id: str,
    agent: AgentRole,
    input_text: str,
    output_text: str,
    response_metadata: dict[str, Any] | None = None,
) -> None:
    input_tokens, output_tokens = normalize_usage(
        input_text=input_text,
        output_text=output_text,
        response_metadata=response_metadata or {},
    )
    db.conversations.track_usage(
        conversation_id=conversation_id,
        agent=agent,
        input_tokens=input_tokens,
        output_tokens=output_tokens,
    )


def normalize_usage(
    *,
    input_text: str,
    output_text: str,
    response_metadata: dict[str, Any],
) -> tuple[int, int]:
    # response_metadata is a provider-shaped blob (OpenAI/Anthropic/Google differ on
    # nesting + key names), so dict[str, Any] is the honest type here.
    token_usage = response_metadata.get("token_usage")
    if isinstance(token_usage, dict):
        prompt_tokens = _as_int(token_usage.get("prompt_tokens") or token_usage.get("input_tokens"))
        completion_tokens = _as_int(token_usage.get("completion_tokens") or token_usage.get("output_tokens"))
        if prompt_tokens or completion_tokens:
            return prompt_tokens, completion_tokens

    usage_metadata = response_metadata.get("usage_metadata")
    if isinstance(usage_metadata, dict):
        prompt_tokens = _as_int(usage_metadata.get("input_tokens"))
        completion_tokens = _as_int(usage_metadata.get("output_tokens"))
        if prompt_tokens or completion_tokens:
            return prompt_tokens, completion_tokens

    return _estimate_tokens(input_text), _estimate_tokens(output_text)


def _estimate_tokens(text: str) -> int:
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, len(stripped.split()))


def _as_int(value: Any) -> int:
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
