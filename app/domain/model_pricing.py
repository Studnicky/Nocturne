"""Hardcoded per-million-token pricing for the providers/models Nocturne can
route through. Rates are USD per million tokens (input, output).

Rates are duplicated from each provider's public pricing page as of the
codebase's current release. They are deliberately a frozen snapshot rather than
a live lookup — cost quotes are demo-grade and must not be treated as billing
truth.
"""
from __future__ import annotations

import logging


logger = logging.getLogger(__name__)


_PRICING: dict[tuple[str, str], tuple[float, float]] = {
    ("anthropic", "claude-haiku-4-5"): (1.00, 5.00),
    ("anthropic", "claude-sonnet-4-6"): (3.00, 15.00),
    ("anthropic", "claude-opus-4-7"): (15.00, 75.00),
    ("openai", "gpt-4o-mini"): (0.15, 0.60),
    ("openai", "gpt-4o"): (2.50, 10.00),
    ("gemini", "gemini-2.5-flash"): (0.075, 0.30),
    ("gemini", "gemini-2.5-flash-lite"): (0.025, 0.10),
    ("gemini", "gemini-2.5-pro"): (1.25, 5.00),
}


def resolve_pricing(provider: str | None, model: str | None) -> tuple[float, float]:
    """Return ``(input_per_million, output_per_million)`` USD rates.

    Lookup strategy:
      1. Normalize ``provider`` to lowercase and try the exact ``(provider,
         model)`` key against the frozen price table.
      2. If ``provider == "google"`` and step 1 missed, retry under the
         ``"gemini"`` alias — :class:`RuntimeOverrideStore` accepts both names
         for the same adapter, but the table keys on ``"gemini"``.
      3. Otherwise return ``(0.0, 0.0)`` and log a warning.

    Unknown pairs (including ``None`` provider or model) intentionally do not
    raise — the demo fallback is zero cost so callers always receive a
    well-formed :class:`ConversationCost` even when the active adapter isn't
    in the price table.
    """
    if provider is None or model is None:
        logger.warning(
            "resolve_pricing called with provider=%r model=%r — returning zero rate",
            provider,
            model,
        )
        return (0.0, 0.0)
    key = (provider.lower(), model)
    if key not in _PRICING:
        # Try a case-insensitive second pass on the "google" alias for Gemini —
        # RuntimeOverrides accepts both "gemini" and "google" as provider names.
        if provider.lower() == "google":
            alt_key = ("gemini", model)
            if alt_key in _PRICING:
                return _PRICING[alt_key]
        logger.warning(
            "resolve_pricing: unknown (provider=%s, model=%s) — returning zero rate",
            provider,
            model,
        )
        return (0.0, 0.0)
    return _PRICING[key]
