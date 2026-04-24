"""Unit test for the single explicit pre/post processing tool contract (PDF §3).

The rest of the suite is E2E — this one is intentionally in-process because the
pre/post contract is the tool boundary the PDF asks us to demonstrate, and mocking
it over HTTP would hide the contract shape.
"""
from __future__ import annotations

from app.domain.visit_preferences import VisitPreferences
from app.tools.geo_tool import GeoLookupTool


def test_geo_tool_pre_and_post_processing_roundtrip():
    preferences = VisitPreferences(city_or_area="SoHo", anchor_location="SoHo")
    tool = GeoLookupTool()

    request = tool.preprocess(preferences)
    assert request.query == "SoHo"
    assert request.params == {"q": "SoHo", "format": "jsonv2", "limit": "1"}

    result = tool.postprocess(
        request,
        [
            {
                "display_name": "SoHo, Manhattan, New York County, New York, United States",
                "lat": "40.7233",
                "lon": "-74.0030",
            }
        ],
    )
    assert result.normalized_area == "SoHo"
    assert result.display_name.startswith("SoHo")
    assert result.lat == 40.7233
    assert result.lon == -74.003
    assert result.fallback_used is False


def test_geo_tool_postprocess_falls_back_when_payload_empty():
    tool = GeoLookupTool()
    preferences = VisitPreferences(city_or_area="Nowhereville")
    request = tool.preprocess(preferences)

    result = tool.postprocess(request, [])
    assert result.fallback_used is True
    assert result.normalized_area == "Nowhereville"
    assert result.lat is None and result.lon is None
