"""Per-agent token usage tracking for the `GET /conversations/{id}/usage` endpoint.

Provider envelopes drift in three dimensions — we decode all three here so
a provider SDK bump doesn't silently under-count tokens (which would then
silently under-bill via the `/cost` endpoint):

1. **Envelope location** — LangChain puts usage under one of three keys:
   ``response_metadata.token_usage`` (older OpenAI binding),
   ``response_metadata.usage`` (Anthropic native),
   ``usage_metadata`` (langchain-core standardized, all providers, newer
   versions). We check them in that priority order.

2. **Key-name aliases** — ``prompt_tokens`` (OpenAI) == ``input_tokens``
   (Anthropic / langchain-core) == ``prompt_token_count`` (Gemini native,
   bypasses langchain). Same for the output side.

3. **Value types** — some providers return strings, some ints.
   :func:`_as_int` coerces both.

Known blind spots (explicit — don't catch silently):
- **Cache-read input tokens** — Anthropic + Gemini bill cached prompt input at
  ~10%. We count them at 100%, so cost is over-reported when caching hits.
- **Reasoning / thinking tokens** — Claude-thinking and Gemini-2.5-pro emit
  separate reasoning tokens; currently lumped into `output_tokens` or dropped.
  A future pass would expose them as a third column on AgentCost.
- When no recognised envelope is present, we fall back to a word-count
  estimate AND emit a warning log so drift becomes visible in operations.
"""
from __future__ import annotations

import logging
from typing import Any

from app.database.manager import db
from app.domain.agent_role import AgentRole


logger = logging.getLogger(__name__)


# Alias sets. Order within each set is search priority (first hit wins).
_INPUT_KEYS: tuple[str, ...] = (
    "input_tokens",         # anthropic, langchain-core usage_metadata
    "prompt_tokens",        # openai
    "prompt_token_count",   # gemini native SDK (bypasses langchain)
)

_OUTPUT_KEYS: tuple[str, ...] = (
    "output_tokens",        # anthropic, langchain-core usage_metadata
    "completion_tokens",    # openai
    "candidates_token_count",  # gemini native SDK
)


def record_agent_usage(
    *,
    conversation_id: str,
    agent: AgentRole,
    input_text: str,
    output_text: str,
    response_metadata: dict[str, Any] | None = None,
) -> None:
    """Decode provider metadata + persist a per-agent usage record.

    Kept as a free function because the database write already routes through
    the aggregate repository (``db.conversations.track_usage``); adding an
    owning class here would create a pointless indirection for one call site.
    """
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
    """Decode (input, output) token counts from a provider response envelope.

    Tries three envelope keys in priority order, then several name aliases
    within the envelope, then falls back to word-count estimation with a
    warning log so drift becomes visible without crashing the request path.
    """
    for envelope_key in ("token_usage", "usage", "usage_metadata"):
        envelope = response_metadata.get(envelope_key)
        if not isinstance(envelope, dict):
            continue
        prompt_tokens = _pick_first(envelope, _INPUT_KEYS)
        completion_tokens = _pick_first(envelope, _OUTPUT_KEYS)
        if prompt_tokens or completion_tokens:
            return prompt_tokens, completion_tokens

    # Some provider bindings set the envelope at the top level instead of
    # nesting it — fall through once more before bailing.
    prompt_tokens = _pick_first(response_metadata, _INPUT_KEYS)
    completion_tokens = _pick_first(response_metadata, _OUTPUT_KEYS)
    if prompt_tokens or completion_tokens:
        return prompt_tokens, completion_tokens

    logger.warning(
        "token_usage.normalize_usage: no recognised metadata envelope (keys=%s) — "
        "falling back to word-count estimate. Provider SDK may have changed shape.",
        sorted(response_metadata.keys()) if isinstance(response_metadata, dict) else type(response_metadata).__name__,
    )
    return _estimate_tokens(input_text), _estimate_tokens(output_text)


def _pick_first(envelope: dict[str, Any], keys: tuple[str, ...]) -> int:
    """Return the first alias value in ``keys`` coerced to int; zero if none."""
    for key in keys:
        if key not in envelope:
            continue
        value = _as_int(envelope[key])
        if value:
            return value
    return 0


def _estimate_tokens(text: str) -> int:
    """Coarse-grained token estimate (whitespace word count).

    Good enough to keep the usage/cost surface non-zero when the real SDK
    envelope is unavailable — definitely NOT accurate enough to bill against.
    """
    stripped = text.strip()
    if not stripped:
        return 0
    return max(1, len(stripped.split()))


def _as_int(value: Any) -> int:
    """Coerce ``value`` to int, tolerating stringified counts and None."""
    try:
        return int(value)
    except (TypeError, ValueError):
        return 0
