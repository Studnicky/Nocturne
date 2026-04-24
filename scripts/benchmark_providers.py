"""Benchmark intake extraction + specialist qualification across providers/models.

Measures: latency, success (non-empty structured output matching schema), slot-fill
completeness on a fixed user message, and qualifier output correctness on a fixed
source snippet.

Usage:
    python scripts/benchmark_providers.py
"""
from __future__ import annotations

import os
import time
from dataclasses import dataclass
from typing import Any

from dotenv import load_dotenv

load_dotenv()

from app.domain.activity_qualification import ActivityQualification
from app.domain.requirement_extraction import RequirementExtraction
from app.domain.source_document import SourceDocument
from app.domain.visit_preferences import VisitPreferences
from app.services.activity_qualifier import ActivityQualifier
from app.services.requirement_extractor import RequirementExtractor


FIXED_USER_MESSAGE = "I'm visiting SoHo this weekend, want art and food in the evening, budget $25-75 per person"

FIXED_SOURCE = SourceDocument(
    id="bench-src-1",
    source_site="timeout.com",
    source_url="https://timeout.com/newyork/art/soho-galleries-food-crawl",
    fetched_at="2026-04-24T00:00:00+00:00",
    query_used="best things to do soho evening art food",
    raw_text=(
        "Spend Saturday evening in SoHo hopping between indie art galleries and "
        "critically-loved tasting menus. Start at Spring Street with contemporary "
        "photography at Howard Gallery (free), then a $45 four-course tasting at "
        "Balthazar. Dress code smart-casual; most venues open till 11pm."
    ),
    content_hash="abc",
    extractor_name="editorial_scout",
    ingest_batch_id="bench",
    conversation_id="bench",
)


@dataclass
class ModelSpec:
    provider: str
    model: str


INTAKE_MODELS: list[ModelSpec] = [
    # Anthropic Claude 4 family — current IDs
    ModelSpec("anthropic", "claude-haiku-4-5"),                # fast + cheapest 4-family
    ModelSpec("anthropic", "claude-sonnet-4-5"),               # prior sonnet
    ModelSpec("anthropic", "claude-sonnet-4-6"),               # current sonnet
    ModelSpec("anthropic", "claude-opus-4-7"),                 # frontier
    # Gemini
    ModelSpec("gemini", "gemini-2.5-flash-lite"),              # cheapest gemini tier
    ModelSpec("gemini", "gemini-2.5-flash"),                   # likely quota-capped on free tier
]

QUALIFIER_MODELS = INTAKE_MODELS


def _adapter(spec: ModelSpec):
    from app.core.adapters import LLMAdapterFactory

    return LLMAdapterFactory.get_adapter(provider=spec.provider, model=spec.model)


def _score_intake(extraction: RequirementExtraction) -> tuple[int, list[str]]:
    """Return (slots_filled, missing)."""
    prefs = extraction.preferences
    slots = {
        "city_or_area": prefs.city_or_area,
        "visit_window": prefs.visit_window,
        "dayparts": prefs.dayparts,
        "interests": prefs.interests,
        "budget": prefs.budget,
    }
    filled = sum(1 for v in slots.values() if v)
    missing = [k for k, v in slots.items() if not v]
    return filled, missing


def _score_qualifier(qualification: ActivityQualification) -> dict[str, Any]:
    activities = qualification.activities
    if not activities:
        return {"count": 0, "has_cost": False, "has_dayparts": False, "has_interests": False}
    first = activities[0]
    return {
        "count": len(activities),
        "has_cost": first.estimated_cost_max is not None or first.estimated_cost_min is not None,
        "has_dayparts": bool(first.dayparts),
        "has_interests": bool(first.interest_tags),
        "title": first.canonical_title[:50],
    }


def bench_intake() -> None:
    print("\n=== INTAKE EXTRACTION (RequirementExtraction) ===")
    print(f"User message: {FIXED_USER_MESSAGE!r}\n")
    print(f"{'provider/model':<38} {'latency':>9} {'slots':>6} {'reqs':>5}   missing")
    print("-" * 100)
    for spec in INTAKE_MODELS:
        try:
            adapter = _adapter(spec)
            extractor = RequirementExtractor(
                adapter=adapter,
                required_slots=["city_or_area", "visit_window", "dayparts", "interests", "budget"],
                max_attempts=1,
            )
            t0 = time.monotonic()
            prefs, reqs, missing = extractor.extract(
                conversation_id="bench",
                current_preferences=VisitPreferences(),
                user_message=FIXED_USER_MESSAGE,
            )
            latency = time.monotonic() - t0
            slot_count = sum(
                1
                for v in [prefs.city_or_area, prefs.visit_window, prefs.dayparts, prefs.interests, prefs.budget]
                if v
            )
            missing_text = ",".join(missing) if missing else "-"
            print(f"{spec.provider+'/'+spec.model:<38} {latency:>8.2f}s {slot_count:>6}/5 {len(reqs):>5}   {missing_text}")
        except Exception as e:
            print(f"{spec.provider+'/'+spec.model:<38}  ERROR: {type(e).__name__}: {str(e)[:60]}")


def bench_qualifier() -> None:
    print("\n=== SPECIALIST QUALIFIER (ActivityQualification) ===")
    print(f"Source snippet: {FIXED_SOURCE.raw_text[:80]!r}...\n")
    print(f"{'provider/model':<38} {'latency':>9} {'count':>5}  {'cost':>4} {'dp':>3} {'int':>4}  title")
    print("-" * 120)
    for spec in QUALIFIER_MODELS:
        try:
            adapter = _adapter(spec)
            qualifier = ActivityQualifier(adapter=adapter, max_attempts=1)
            t0 = time.monotonic()
            activities = qualifier.qualify(
                source_document=FIXED_SOURCE,
                preferences=VisitPreferences(city_or_area="SoHo", dayparts=["evening"], interests=["art", "food"]),
                worker_category="editorial",
                conversation_id="bench",
                ingest_batch_id="bench",
            )
            latency = time.monotonic() - t0
            if not activities:
                print(f"{spec.provider+'/'+spec.model:<38} {latency:>8.2f}s    -      -   -    -   (no activities qualified)")
                continue
            a = activities[0]
            cost_ok = "Y" if (a.estimated_cost_max or a.estimated_cost_min) else "N"
            dp_ok = "Y" if a.dayparts else "N"
            int_ok = "Y" if a.interest_tags else "N"
            print(f"{spec.provider+'/'+spec.model:<38} {latency:>8.2f}s {len(activities):>5}  {cost_ok:>4} {dp_ok:>3} {int_ok:>4}  {a.canonical_title[:50]}")
        except Exception as e:
            print(f"{spec.provider+'/'+spec.model:<38}  ERROR: {type(e).__name__}: {str(e)[:60]}")


if __name__ == "__main__":
    if not os.environ.get("ANTHROPIC_API_KEY"):
        print("ANTHROPIC_API_KEY missing — skipping anthropic runs")
    if not os.environ.get("GOOGLE_API_KEY"):
        print("GOOGLE_API_KEY missing — skipping gemini runs")
    bench_intake()
    bench_qualifier()
