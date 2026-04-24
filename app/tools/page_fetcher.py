from __future__ import annotations

import httpx
from bs4 import BeautifulSoup


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)


class PageFetcher:
    """Fetches a URL and returns cleaned body text. Keyless, timeout-bound,
    resilient: any exception returns an empty string so the worker falls back
    to the search snippet."""

    def __init__(self, *, timeout_seconds: float = 6.0, max_chars: int = 8000) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_chars = max_chars

    def fetch(self, url: str) -> str:
        try:
            response = httpx.get(
                url,
                headers={"User-Agent": DEFAULT_USER_AGENT, "Accept": "text/html,application/xhtml+xml"},
                timeout=self.timeout_seconds,
                follow_redirects=True,
            )
            response.raise_for_status()
        except Exception:
            return ""
        return self._extract_text(response.text)

    def _extract_text(self, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "svg"]):
            tag.decompose()
        text = soup.get_text(separator="\n", strip=True)
        # Collapse long blank runs and clamp.
        lines = [line for line in text.splitlines() if line.strip()]
        joined = "\n".join(lines)
        return joined[: self.max_chars]
