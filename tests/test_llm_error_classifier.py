"""Unit tests for the LLM error classifier heuristics.

Grouped into one test per `LLMErrorReason` bucket plus one for retry-after
extraction — each test iterates every known provider phrasing so a new
phrasing is a one-line addition that does not inflate the test count.
"""
from __future__ import annotations

from app.domain.llm_error import LLMErrorClassifier, LLMErrorReason


_PROVIDER = "anthropic"
_MODEL = "claude-haiku-4-5"


def _classify(message: str):
    return LLMErrorClassifier.classify(
        error=RuntimeError(message),
        provider=_PROVIDER,
        model=_MODEL,
    )


def _assert_reason_for_all(messages: list[str], expected: LLMErrorReason) -> None:
    for message in messages:
        invocation_error = _classify(message)
        assert invocation_error.reason is expected, (
            f"{message!r} expected {expected} got {invocation_error.reason}"
        )
        assert invocation_error.provider == _PROVIDER
        assert invocation_error.model == _MODEL
        assert invocation_error.user_facing_message()


def test_quota_exhausted_phrasings() -> None:
    _assert_reason_for_all(
        [
            "RESOURCE_EXHAUSTED",
            "429 Too Many Requests",
            "rate limit exceeded",
            "Quota exceeded for metric generativelanguage.googleapis.com/generate_requests",
        ],
        LLMErrorReason.QUOTA_EXHAUSTED,
    )


def test_credit_exhausted_phrasings() -> None:
    _assert_reason_for_all(
        [
            "Your credit balance is too low to process this request",
            "insufficient_quota",
        ],
        LLMErrorReason.CREDIT_EXHAUSTED,
    )


def test_auth_failed_phrasings() -> None:
    _assert_reason_for_all(
        [
            "invalid_api_key",
            "401 Unauthorized",
            "authentication failed",
        ],
        LLMErrorReason.AUTH_FAILED,
    )


def test_model_not_found_phrasings() -> None:
    _assert_reason_for_all(
        [
            "not_found_error: model does not exist",
            "model not found: gpt-42",
        ],
        LLMErrorReason.MODEL_NOT_FOUND,
    )


def test_timeout_phrasings() -> None:
    _assert_reason_for_all(
        ["Read timed out", "connection timeout"],
        LLMErrorReason.TIMEOUT,
    )


def test_unknown_phrasing_falls_through_to_unknown() -> None:
    result = _classify("some weird backend error")
    assert result.reason is LLMErrorReason.UNKNOWN
    assert result.user_facing_message()


def test_classify_extracts_retry_after_when_phrased_in_message() -> None:
    """Retry-After extraction covers three representative phrasings in one test:
    an explicit ``retry in 39.3s`` suffix, a colloquial ``retry in 5s`` form, and
    a negative case where no retry hint is available."""
    cases: list[tuple[str, float | None]] = [
        ("429 Too Many Requests. Please retry in 39.3s", 39.3),
        ("rate limit exceeded, retry in 5s", 5.0),
        ("RESOURCE_EXHAUSTED quota", None),
    ]
    for message, expected_retry_after in cases:
        invocation_error = _classify(message)
        assert invocation_error.retry_after_seconds == expected_retry_after, (
            f"retry-after mismatch for {message!r}: got {invocation_error.retry_after_seconds}"
        )
        assert invocation_error.user_facing_message()
