from __future__ import annotations

from urllib.parse import urlparse

from ddgs import DDGS

from app.domain.strict_model import StrictModel


class WebSearchResult(StrictModel):
    title: str
    snippet: str
    url: str
    source_site: str


class WebSearchTool:
    """Simple internet retriever that returns structured search results."""

    def __init__(self) -> None:
        self.ddgs = DDGS()

    def search(self, query: str, *, site: str | None = None, max_results: int = 5) -> list[WebSearchResult]:
        effective_query = query if not site else f"site:{site} {query}"
        try:
            raw_results = self.ddgs.text(effective_query, max_results=max_results)
        except Exception:
            return []

        results: list[WebSearchResult] = []
        for raw_result in raw_results:
            url = str(raw_result.get("href") or "").strip()
            title = str(raw_result.get("title") or "").strip()
            snippet = str(raw_result.get("body") or "").strip()
            if not url or not title:
                continue
            results.append(
                WebSearchResult(
                    title=title,
                    snippet=snippet,
                    url=url,
                    source_site=_extract_source_site(url),
                )
            )
        return results


def _extract_source_site(url: str) -> str:
    parsed = urlparse(url)
    return parsed.netloc or "unknown"
