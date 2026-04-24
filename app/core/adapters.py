from __future__ import annotations

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_openai import ChatOpenAI

from app.core.config import settings
from app.core.runtime_overrides import RuntimeOverrideStore


class LLMAdapterFactory:
    """Adapter factory for OpenAI, Anthropic, and Gemini."""

    @staticmethod
    def get_adapter(
        *,
        provider: str | None = None,
        model: str | None = None,
        api_key: str | None = None,
        base_url: str | None = None,
        **kwargs,
    ) -> BaseChatModel:
        """Build a LangChain chat model for the requested provider/model.

        Resolution order for every field is explicit argument → runtime override
        (``RuntimeOverrideStore``) → ``Settings`` default. ``provider`` defaults
        to ``settings.default_provider`` (falling back to ``"anthropic"``) and
        ``model`` defaults to ``settings.model_name``.

        Per-provider behaviour:

        - ``openai`` — returns ``ChatOpenAI``. Missing keys surface later, on
          first call to the provider.
        - ``anthropic`` — returns ``ChatAnthropic``. Same late-binding of key
          validation.
        - ``gemini`` / ``google`` — returns ``ChatGoogleGenerativeAI``. The
          Google key is validated eagerly: a missing key raises
          ``ValueError("Gemini provider requires GOOGLE_API_KEY")`` before any
          request is issued.

        Any other provider string raises ``ValueError`` with an
        ``Unsupported LLM provider`` message. ``base_url`` is accepted for
        API compatibility but is not currently forwarded to the provider SDKs;
        extra ``**kwargs`` pass through verbatim.
        """
        overrides = RuntimeOverrideStore.current()
        target_provider = (provider or settings.default_provider or "anthropic").lower()
        target_model = model or settings.model_name

        if target_provider == "openai":
            return ChatOpenAI(
                api_key=api_key or overrides.openai_api_key or settings.openai_api_key,
                model=target_model,
                **kwargs,
            )
        if target_provider == "anthropic":
            return ChatAnthropic(
                api_key=api_key or overrides.anthropic_api_key or settings.anthropic_api_key,
                model=target_model,
                **kwargs,
            )
        if target_provider in {"gemini", "google"}:
            resolved_key = api_key or overrides.google_api_key or settings.google_api_key
            if not resolved_key:
                raise ValueError("Gemini provider requires GOOGLE_API_KEY")
            return ChatGoogleGenerativeAI(
                google_api_key=resolved_key,
                model=target_model,
                **kwargs,
            )
        raise ValueError(f"Unsupported LLM provider: {target_provider}")
