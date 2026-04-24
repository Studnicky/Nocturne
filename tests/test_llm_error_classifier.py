"""Unit tests for the LLM error classifier heuristics."""
from __future__ import annotations

import pytest

from app.domain.llm_error import (
    LLMErrorClassifier,
    LLMErrorReason,
)


_PROVIDER = "anthropic"
_MODEL = "claude-haiku-4-5"


@pytest.mark.parametrize(
    "message, expected_reason",
    [
        ("RESOURCE_EXHAUSTED", LLMErrorReason.QUOTA_EXHAUSTED),
        ("429 Too Many Requests", LLMErrorReason.QUOTA_EXHAUSTED),
        ("rate limit exceeded", LLMErrorReason.QUOTA_EXHAUSTED),
        ("Quota exceeded for metric generativelanguage.googleapis.com/generate_requests",
         LLMErrorReason.QUOTA_EXHAUSTED),
        ("Your credit balance is too low to process this request",
         LLMErrorReason.CREDIT_EXHAUSTED),
        ("insufficient_quota", LLMErrorReason.CREDIT_EXHAUSTED),
        ("invalid_api_key", LLMErrorReason.AUTH_FAILED),
        ("401 Unauthorized", LLMErrorReason.AUTH_FAILED),
        ("authentication failed", LLMErrorReason.AUTH_FAILED),
        ("not_found_error: model does not exist",
         LLMErrorReason.MODEL_NOT_FOUND),
        ("model not found: gpt-42", LLMErrorReason.MODEL_NOT_FOUND),
        ("Read timed out", LLMErrorReason.TIMEOUT),
        ("connection timeout", LLMErrorReason.TIMEOUT),
        ("some weird backend error", LLMErrorReason.UNKNOWN),
    ],
)
def test_classify_reason_from_message(message: str, expected_reason: LLMErrorReason) -> None:
    invocation_error = LLMErrorClassifier.classify(
        error=RuntimeError(message),
        provider=_PROVIDER,
        model=_MODEL,
    )
    assert invocation_error.reason is expected_reason
    assert invocation_error.provider == _PROVIDER
    assert invocation_error.model == _MODEL
    assert invocation_error.user_facing_message()


@pytest.mark.parametrize(
    "message, expected_retry_after",
    [
        ("429 Too Many Requests. Please retry in 39.3s", 39.3),
        ("rate limit exceeded, retry in 5s", 5.0),
        ("RESOURCE_EXHAUSTED quota", None),
    ],
)
def test_classify_extracts_retry_after(message: str, expected_retry_after: float | None) -> None:
    invocation_error = LLMErrorClassifier.classify(
        error=RuntimeError(message),
        provider=_PROVIDER,
        model=_MODEL,
    )
    assert invocation_error.retry_after_seconds == expected_retry_after
    assert invocation_error.user_facing_message()
