from __future__ import annotations

import ipaddress
import logging
import socket
from urllib.parse import urlparse

import httpx
from bs4 import BeautifulSoup


logger = logging.getLogger(__name__)


DEFAULT_USER_AGENT = (
    "Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/120.0.0.0 Safari/537.36"
)

_ALLOWED_SCHEMES = {"http", "https"}

# Networks forbidden for outbound fetches — SSRF defence. Covers loopback,
# RFC1918 private space, link-local (incl. AWS IMDS 169.254.169.254),
# unspecified, plus the IPv6 analogues.
_BLOCKED_V4_NETWORKS: tuple[ipaddress.IPv4Network, ...] = (
    ipaddress.IPv4Network("0.0.0.0/8"),
    ipaddress.IPv4Network("10.0.0.0/8"),
    ipaddress.IPv4Network("127.0.0.0/8"),
    ipaddress.IPv4Network("169.254.0.0/16"),
    ipaddress.IPv4Network("172.16.0.0/12"),
    ipaddress.IPv4Network("192.168.0.0/16"),
)

_BLOCKED_V6_NETWORKS: tuple[ipaddress.IPv6Network, ...] = (
    ipaddress.IPv6Network("::1/128"),
    ipaddress.IPv6Network("fc00::/7"),
    ipaddress.IPv6Network("fe80::/10"),
)


class PageFetcher:
    """Fetches a URL and returns cleaned body text. Keyless, timeout-bound,
    resilient: any exception (including a failed SSRF pre-check) returns an
    empty string so the worker falls back to the search snippet.

    SSRF guard: only http(s) URLs whose resolved hostname does not point at
    loopback, link-local, or RFC1918 private space are allowed through."""

    def __init__(self, *, timeout_seconds: float = 6.0, max_chars: int = 8000) -> None:
        self.timeout_seconds = timeout_seconds
        self.max_chars = max_chars

    def fetch(self, url: str) -> str:
        if not self._is_safe_url(url):
            return ""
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

    def _is_safe_url(self, url: str) -> bool:
        try:
            parsed = urlparse(url)
        except Exception:
            logger.warning("PageFetcher: unparseable url rejected: %r", url)
            return False
        scheme = (parsed.scheme or "").lower()
        if scheme not in _ALLOWED_SCHEMES:
            logger.warning("PageFetcher: scheme %r rejected for url %r", scheme, url)
            return False
        hostname = parsed.hostname
        if not hostname:
            logger.warning("PageFetcher: missing hostname in url %r", url)
            return False
        # Resolve hostname → IPs. A short timeout keeps the pre-check snappy
        # even if DNS is slow; failure rejects the URL outright.
        original_timeout = socket.getdefaulttimeout()
        try:
            socket.setdefaulttimeout(min(self.timeout_seconds, 2.0))
            try:
                infos = socket.getaddrinfo(hostname, None)
            finally:
                socket.setdefaulttimeout(original_timeout)
        except Exception as error:
            logger.warning("PageFetcher: DNS lookup failed for %r: %s", hostname, error)
            return False
        for info in infos:
            sockaddr = info[4]
            ip_str = sockaddr[0]
            try:
                ip = ipaddress.ip_address(ip_str)
            except ValueError:
                logger.warning("PageFetcher: unparseable resolved IP %r for %r", ip_str, hostname)
                return False
            if self._is_blocked_ip(ip):
                logger.warning("PageFetcher: blocked IP %s for host %r (SSRF guard)", ip, hostname)
                return False
        return True

    @staticmethod
    def _is_blocked_ip(ip: ipaddress.IPv4Address | ipaddress.IPv6Address) -> bool:
        if isinstance(ip, ipaddress.IPv4Address):
            return any(ip in network for network in _BLOCKED_V4_NETWORKS)
        return any(ip in network for network in _BLOCKED_V6_NETWORKS)

    def _extract_text(self, html: str) -> str:
        soup = BeautifulSoup(html, "html.parser")
        for tag in soup(["script", "style", "noscript", "nav", "footer", "header", "aside", "svg"]):
            tag.decompose()
        text = soup.get_text(separator="\n", strip=True)
        # Collapse long blank runs and clamp.
        lines = [line for line in text.splitlines() if line.strip()]
        joined = "\n".join(lines)
        return joined[: self.max_chars]
