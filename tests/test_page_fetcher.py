"""Unit tests for PageFetcher HTML cleanup and resilience behaviours."""
from __future__ import annotations

from typing import Any

import httpx
import pytest

from app.tools.page_fetcher import PageFetcher


_VISIBLE_BODY_TEXT = "Greenpoint Saturday Night Jazz Club"


def _raw_html() -> str:
    return f"""
    <html>
      <head>
        <style>body {{ color: red; }}</style>
        <script>window.__TRACK__ = true;</script>
      </head>
      <body>
        <header>HeaderNavContents SiteTitle</header>
        <nav>NavLinkOne NavLinkTwo NavLinkThree</nav>
        <main>
          <h1>{_VISIBLE_BODY_TEXT}</h1>
          <p>An intimate basement venue hosting live music every weekend.</p>
        </main>
        <footer>FooterCopyright 2026</footer>
      </body>
    </html>
    """


class _FakeRaisingResponse:
    text = ""

    def raise_for_status(self) -> None:
        raise httpx.HTTPStatusError(
            "simulated 404",
            request=httpx.Request("GET", "http://example.invalid"),
            response=httpx.Response(404),
        )


def test_extract_text_strips_tags_and_clamps() -> None:
    fetcher = PageFetcher(max_chars=400)

    result = fetcher._extract_text(_raw_html())

    assert _VISIBLE_BODY_TEXT in result
    assert "An intimate basement venue" in result
    for forbidden in (
        "window.__TRACK__",
        "color: red",
        "HeaderNavContents",
        "NavLinkOne",
        "FooterCopyright",
        "<script",
        "<style",
        "<nav",
        "<header",
        "<footer",
    ):
        assert forbidden not in result, f"expected {forbidden!r} stripped from output"
    assert len(result) <= 400


def test_fetch_returns_empty_on_timeout(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(*_args: Any, **_kwargs: Any) -> Any:
        raise httpx.ReadTimeout("simulated")

    monkeypatch.setattr("app.tools.page_fetcher.httpx.get", fake)

    result = PageFetcher(timeout_seconds=1).fetch("http://example.invalid")

    assert result == ""


def test_fetch_returns_empty_on_4xx(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake(*_args: Any, **_kwargs: Any) -> _FakeRaisingResponse:
        return _FakeRaisingResponse()

    monkeypatch.setattr("app.tools.page_fetcher.httpx.get", fake)

    result = PageFetcher().fetch("http://example.invalid/missing")

    assert result == ""
