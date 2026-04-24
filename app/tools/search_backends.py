"""Search backends — pluggable fan-out targets for the scout subgraph.

Three backends, same return shape (``list[WebSearchResult]``):

- ``DDGBackend``          — DuckDuckGo scrape (keyless; default).
- ``AnthropicWebBackend`` — Claude's server-side ``web_search`` tool.
- ``GeminiWebBackend``    — Gemini's Google Search grounding.

Each worker in ``agents_config.yaml`` picks one via ``search_backend``.
Failures are caught and returned as an empty list so the scout graph's
aggregate step records a failed ``RetrievalJob`` rather than crashing.
"""
from __future__ import annotations

import logging
from typing import Protocol
from urllib.parse import urlparse

from app.core.runtime_overrides import RuntimeOverrideStore
from app.tools.web_tool import WebSearchResult, WebSearchTool


logger = logging.getLogger(__name__)


class SearchBackend(Protocol):
    def search(self, query: str, *, site: str | None, max_results: int) -> list[WebSearchResult]: ...


class DDGBackend:
    def __init__(self, tool: WebSearchTool | None = None) -> None:
        self._tool = tool or WebSearchTool()

    def search(self, query: str, *, site: str | None, max_results: int) -> list[WebSearchResult]:
        return self._tool.search(query, site=site, max_results=max_results)


class AnthropicWebBackend:
    """Uses Claude's server-side web_search tool.

    Claude invokes the tool internally, returns tool_result blocks containing
    web_search_result items with {url, title}. We map those into WebSearchResult.

    Note: ``site`` is intentionally ignored. Prepending ``site:foo.com`` to a
    native-tool prompt doesn't meaningfully constrain the search — and it
    sometimes confuses the model into searching the literal ``site:foo.com``
    token as a phrase. Configure ``source_sites: []`` for this backend.
    """

    DEFAULT_MODEL = "claude-haiku-4-5"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or self.DEFAULT_MODEL

    def search(self, query: str, *, site: str | None, max_results: int) -> list[WebSearchResult]:
        from anthropic import Anthropic

        api_key = RuntimeOverrideStore.current().anthropic_api_key
        if not api_key:
            from app.core.config import settings
            api_key = settings.anthropic_api_key
        if not api_key:
            logger.warning("AnthropicWebBackend: no api key — returning empty")
            return []

        # ``site`` is deliberately unused — see class docstring.
        del site
        try:
            client = Anthropic(api_key=api_key)
            response = client.messages.create(
                model=self.model,
                max_tokens=1024,
                messages=[{"role": "user", "content": f"Search the web for real current events matching: {query}. Use the web_search tool."}],
                tools=[{"type": "web_search_20250305", "name": "web_search", "max_uses": 1}],
            )
        except Exception as error:
            logger.warning("AnthropicWebBackend search failed: %s: %s", type(error).__name__, str(error)[:200])
            return []

        results: list[WebSearchResult] = []
        for block in getattr(response, "content", []) or []:
            block_type = getattr(block, "type", None)
            if block_type != "web_search_tool_result":
                continue
            block_content = getattr(block, "content", None) or []
            for hit in block_content:
                hit_type = getattr(hit, "type", None)
                if hit_type != "web_search_result":
                    continue
                url = getattr(hit, "url", "") or ""
                title = getattr(hit, "title", "") or ""
                if not url or not title:
                    continue
                results.append(
                    WebSearchResult(
                        title=title,
                        snippet=title,  # Claude doesn't expose raw snippet — use title; PageFetcher pulls body later
                        url=url,
                        source_site=urlparse(url).netloc or "web",
                    )
                )
                if len(results) >= max_results:
                    break
            if len(results) >= max_results:
                break
        return results


class GeminiWebBackend:
    """Uses Gemini's Google Search grounding.

    The model answers with citations; we pull the grounding chunks out as our
    search hits.

    Note: ``site`` is intentionally ignored. Native Google Search grounding
    already resolves relevant hosts; injecting ``site:foo.com`` into the prompt
    tends to be interpreted as a literal phrase rather than a constraint.
    Configure ``source_sites: []`` for this backend.
    """

    DEFAULT_MODEL = "gemini-2.5-flash"

    def __init__(self, model: str | None = None) -> None:
        self.model = model or self.DEFAULT_MODEL

    def search(self, query: str, *, site: str | None, max_results: int) -> list[WebSearchResult]:
        api_key = RuntimeOverrideStore.current().google_api_key
        if not api_key:
            from app.core.config import settings
            api_key = settings.google_api_key
        if not api_key:
            logger.warning("GeminiWebBackend: no api key — returning empty")
            return []

        # ``site`` is deliberately unused — see class docstring.
        del site
        try:
            from google import genai
            from google.genai import types

            client = genai.Client(api_key=api_key)
            response = client.models.generate_content(
                model=self.model,
                contents=f"Find {max_results} real current web pages matching: {query}. Use Google Search.",
                config=types.GenerateContentConfig(
                    tools=[types.Tool(google_search=types.GoogleSearch())],
                ),
            )
        except Exception as error:
            logger.warning("GeminiWebBackend search failed: %s: %s", type(error).__name__, str(error)[:200])
            return []

        results: list[WebSearchResult] = []
        candidate = (getattr(response, "candidates", None) or [None])[0]
        grounding = getattr(candidate, "grounding_metadata", None) if candidate else None
        chunks = getattr(grounding, "grounding_chunks", None) or []
        for chunk in chunks:
            web = getattr(chunk, "web", None)
            if web is None:
                continue
            url = getattr(web, "uri", "") or ""
            title = getattr(web, "title", "") or ""
            if not url or not title:
                continue
            results.append(
                WebSearchResult(
                    title=title,
                    snippet=title,
                    url=url,
                    source_site=urlparse(url).netloc or "web",
                )
            )
            if len(results) >= max_results:
                break
        return results


_BACKEND_REGISTRY: dict[str, type] = {
    "ddg": DDGBackend,
    "anthropic": AnthropicWebBackend,
    "gemini": GeminiWebBackend,
}


def backend_for(name: str | None) -> SearchBackend:
    key = (name or "ddg").lower()
    cls = _BACKEND_REGISTRY.get(key)
    if cls is None:
        logger.warning("unknown search_backend %r — falling back to ddg", name)
        cls = DDGBackend
    return cls()
