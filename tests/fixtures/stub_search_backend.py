"""Deterministic stand-in for `app.tools.search_backends.SearchBackend`."""
from __future__ import annotations

from app.tools.web_tool import WebSearchResult


class StubSearchBackend:
    def __init__(self, results: list[WebSearchResult]) -> None:
        self._results = list(results)
        self.last_query: str | None = None
        self.last_site: str | None = None
        self.last_max_results: int | None = None

    def search(
        self,
        query: str,
        *,
        site: str | None = None,
        max_results: int = 5,
    ) -> list[WebSearchResult]:
        self.last_query = query
        self.last_site = site
        self.last_max_results = max_results
        return self._results[:max_results]
