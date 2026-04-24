"""Deterministic stand-in for `app.tools.page_fetcher.PageFetcher`."""
from __future__ import annotations


class StubPageFetcher:
    def __init__(
        self,
        body_map: dict[str, str] | None = None,
        default_body: str = "",
    ) -> None:
        self._map: dict[str, str] = dict(body_map or {})
        self._default: str = default_body

    def fetch(self, url: str) -> str:
        return self._map.get(url, self._default)
