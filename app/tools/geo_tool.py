from __future__ import annotations

from typing import Any

import httpx

from app.domain.strict_model import StrictModel
from app.domain.visit_preferences import VisitPreferences


class GeoLookupRequest(StrictModel):
    query: str
    params: dict[str, str]


class GeoLookupResult(StrictModel):
    normalized_area: str
    display_name: str
    lat: float | None = None
    lon: float | None = None
    raw_query: str
    fallback_used: bool = False


class GeoLookupTool:
    """Explicit preprocess -> fetch -> postprocess tool contract."""

    endpoint: str = "https://nominatim.openstreetmap.org/search"

    def __init__(self, *, max_attempts: int = 1, timeout_seconds: float = 10.0) -> None:
        self.max_attempts = max(1, max_attempts)
        self.timeout_seconds = timeout_seconds

    def preprocess(self, preferences: VisitPreferences) -> GeoLookupRequest:
        query = preferences.anchor_location or preferences.city_or_area or ""
        query = query.strip()
        if not query:
            raise ValueError("Geo lookup requires city_or_area or anchor_location")

        params = {
            "q": query,
            "format": "jsonv2",
            "limit": "1",
        }
        return GeoLookupRequest(query=query, params=params)

    def fetch(self, request: GeoLookupRequest) -> list[dict[str, Any]]:
        headers = {
            "Accept": "application/json",
            "User-Agent": "nocturne/0.1 (+https://example.local/nocturne)",
        }
        response = httpx.get(self.endpoint, params=request.params, headers=headers, timeout=self.timeout_seconds)
        response.raise_for_status()
        payload = response.json()
        if not isinstance(payload, list):
            raise ValueError("Unexpected geo lookup payload")
        return payload

    def postprocess(self, request: GeoLookupRequest, payload: list[dict[str, Any]]) -> GeoLookupResult:
        if not payload:
            return GeoLookupResult(
                normalized_area=request.query,
                display_name=request.query,
                raw_query=request.query,
                fallback_used=True,
            )

        best_match = payload[0]
        lat = _safe_float(best_match.get("lat"))
        lon = _safe_float(best_match.get("lon"))
        display_name = str(best_match.get("display_name") or request.query)

        return GeoLookupResult(
            normalized_area=request.query,
            display_name=display_name,
            lat=lat,
            lon=lon,
            raw_query=request.query,
        )

    def run(self, preferences: VisitPreferences) -> GeoLookupResult:
        request = self.preprocess(preferences)
        for _attempt in range(self.max_attempts):
            try:
                payload = self.fetch(request)
                return self.postprocess(request, payload)
            except Exception:
                continue
        return GeoLookupResult(
            normalized_area=request.query,
            display_name=request.query,
            raw_query=request.query,
            fallback_used=True,
        )


def _safe_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        return float(value)
    except (TypeError, ValueError):
        return None
