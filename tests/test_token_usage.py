"""Direct coverage for :mod:`app.services.token_usage`.

Usage tracking is a PDF-required feature (§8). The extractor and qualifier
hand raw provider response_metadata to :func:`normalize_usage`; we verify the
three decoding shapes plus the word-count fallback and make sure the tuple
that ultimately lands in the SPARQL store is non-zero.
"""
from __future__ import annotations

import pytest

from app.services.token_usage import normalize_usage


@pytest.mark.parametrize(
    ("response_metadata", "expected_input", "expected_output"),
    [
        # OpenAI-style: response_metadata["token_usage"]["prompt_tokens" | "completion_tokens"]
        (
            {"token_usage": {"prompt_tokens": 123, "completion_tokens": 45}},
            123,
            45,
        ),
        # Anthropic-via-langchain shape: same envelope but input_tokens/output_tokens
        (
            {"token_usage": {"input_tokens": 200, "output_tokens": 60}},
            200,
            60,
        ),
        # langchain-core standard: response_metadata["usage_metadata"]
        (
            {"usage_metadata": {"input_tokens": 42, "output_tokens": 7}},
            42,
            7,
        ),
        # token_usage present but zero — falls through to usage_metadata
        (
            {
                "token_usage": {"prompt_tokens": 0, "completion_tokens": 0},
                "usage_metadata": {"input_tokens": 10, "output_tokens": 3},
            },
            10,
            3,
        ),
    ],
)
def test_normalize_usage_prefers_provider_metadata_over_estimation(
    response_metadata: dict, expected_input: int, expected_output: int
) -> None:
    input_tokens, output_tokens = normalize_usage(
        input_text="word word word " * 50,  # large sentinel the estimator would overshoot on
        output_text="reply " * 30,
        response_metadata=response_metadata,
    )
    assert input_tokens == expected_input
    assert output_tokens == expected_output


def test_normalize_usage_falls_back_to_word_count_when_metadata_absent() -> None:
    input_tokens, output_tokens = normalize_usage(
        input_text="hello world three four five",
        output_text="one two three",
        response_metadata={},
    )
    assert input_tokens == 5
    assert output_tokens == 3


def test_normalize_usage_returns_zero_for_empty_strings_without_metadata() -> None:
    assert normalize_usage(input_text="", output_text="   ", response_metadata={}) == (0, 0)


def test_normalize_usage_ignores_malformed_metadata() -> None:
    # Provider returned something unexpected (e.g. a string instead of a dict).
    # We should gracefully fall through to estimation without raising.
    input_tokens, output_tokens = normalize_usage(
        input_text="one two three",
        output_text="four five",
        response_metadata={"token_usage": "???", "usage_metadata": 42},
    )
    assert input_tokens == 3
    assert output_tokens == 2
