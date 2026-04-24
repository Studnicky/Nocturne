from __future__ import annotations

from typing import Optional

from langchain_anthropic import ChatAnthropic
from langchain_core.language_models.chat_models import BaseChatModel
from langchain_google_genai import ChatGoogleGenerativeAI
from langchain_ollama import ChatOllama
from langchain_openai import ChatOpenAI

from app.core.config import settings
from app.core.runtime_overrides import RuntimeOverrideStore


class LLMAdapterFactory:
    """Adapter factory for OpenAI, Anthropic, Gemini, and Ollama."""

    @staticmethod
    def get_adapter(
        provider: Optional[str] = None,
        model: Optional[str] = None,
        api_key: Optional[str] = None,
        base_url: Optional[str] = None,
        **kwargs,
    ) -> BaseChatModel:
        overrides = RuntimeOverrideStore.current()
        target_provider = (provider or settings.default_provider or "ollama").lower()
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
        if target_provider == "ollama":
            return ChatOllama(
                model=target_model,
                base_url=base_url or overrides.ollama_base_url or settings.ollama_base_url,
                **kwargs,
            )
        raise ValueError(f"Unsupported LLM provider: {target_provider}")
