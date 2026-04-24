from __future__ import annotations

import re
from enum import Enum


class LLMErrorReason(str, Enum):
    QUOTA_EXHAUSTED = "quota_exhausted"
    CREDIT_EXHAUSTED = "credit_exhausted"
    AUTH_FAILED = "auth_failed"
    MODEL_NOT_FOUND = "model_not_found"
    TIMEOUT = "timeout"
    SCHEMA_VIOLATION = "schema_violation"
    UNKNOWN = "unknown"


class LLMInvocationError(Exception):
    def __init__(
        self,
        *,
        reason: LLMErrorReason,
        provider: str,
        model: str,
        detail: str,
        retry_after_seconds: float | None = None,
    ) -> None:
        self.reason = reason
        self.provider = provider
        self.model = model
        self.detail = detail
        self.retry_after_seconds = retry_after_seconds
        super().__init__(f"[{provider}/{model}] {reason.value}: {detail[:300]}")

    def user_facing_message(self) -> str:
        if self.reason is LLMErrorReason.QUOTA_EXHAUSTED:
            hint = f" (retry after ~{int(self.retry_after_seconds)}s)" if self.retry_after_seconds else ""
            return f"The LLM provider hit its quota{hint}. Try again shortly or switch providers via PUT /settings."
        if self.reason is LLMErrorReason.CREDIT_EXHAUSTED:
            return "The LLM provider reports no remaining credit. Top up the account or switch providers via PUT /settings."
        if self.reason is LLMErrorReason.AUTH_FAILED:
            return "The LLM provider rejected the API key. Set a valid key via PUT /settings or the environment."
        if self.reason is LLMErrorReason.MODEL_NOT_FOUND:
            return f"The configured model '{self.model}' does not exist on {self.provider}. Update agents_config.yaml or PUT /settings."
        if self.reason is LLMErrorReason.TIMEOUT:
            return "The LLM provider timed out. The request may succeed on retry."
        if self.reason is LLMErrorReason.SCHEMA_VIOLATION:
            return "The LLM produced output that did not match the required schema. Refine the prompt or switch models."
        return "The LLM call failed. See observability logs for details."


_RETRY_AFTER_RE = re.compile(r"retry\s*(?:in)?\s*(\d+(?:\.\d+)?)\s*s", re.IGNORECASE)


class LLMErrorClassifier:
    @staticmethod
    def classify(*, error: Exception, provider: str, model: str) -> LLMInvocationError:
        text = str(error)
        lower = text.lower()
        retry_after = _extract_retry_after(lower)

        if "resource_exhausted" in lower or "429" in text or "rate limit" in lower or "quota exceeded" in lower:
            reason = LLMErrorReason.QUOTA_EXHAUSTED
        elif "credit balance is too low" in lower or "insufficient_quota" in lower:
            reason = LLMErrorReason.CREDIT_EXHAUSTED
        elif "invalid_api_key" in lower or "authentication" in lower or "401" in text or "unauthorized" in lower:
            reason = LLMErrorReason.AUTH_FAILED
        elif "not_found_error" in lower or "model not found" in lower or "does not exist" in lower:
            reason = LLMErrorReason.MODEL_NOT_FOUND
        elif "timeout" in lower or "timed out" in lower:
            reason = LLMErrorReason.TIMEOUT
        elif "validation" in lower and "schema" in lower:
            reason = LLMErrorReason.SCHEMA_VIOLATION
        else:
            reason = LLMErrorReason.UNKNOWN

        return LLMInvocationError(
            reason=reason,
            provider=provider,
            model=model,
            detail=text,
            retry_after_seconds=retry_after,
        )


def _extract_retry_after(message: str) -> float | None:
    match = _RETRY_AFTER_RE.search(message)
    if not match:
        return None
    try:
        return float(match.group(1))
    except ValueError:
        return None
