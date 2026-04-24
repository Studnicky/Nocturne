"""In-process pipeline test for PDF §6: intake → handoff → retrieve → qualify
→ gate → rank → propose, driven by deterministic fixture stubs.

Uses `tests.fixtures.stub_chat_model.StubChatModel` to mock structured outputs
for both the intake extractor and the specialist qualifier, and
`tests.fixtures.stub_search_backend.StubSearchBackend` to mock web search.
This supersedes the old inline ``test_full_pipeline_with_mocked_llm_produces_qualified_proposal``
in the E2E file — same coverage, cleaner assembly.
"""
from __future__ import annotations

from datetime import date as _date

from app.domain.activity_draft import ActivityDraft
from app.domain.activity_qualification import ActivityQualification
from app.domain.budget_range import BudgetRange
from app.domain.requirement_draft import RequirementDraft
from app.domain.requirement_extraction import RequirementExtraction
from app.domain.requirement_relation import RequirementRelation
from app.domain.trip_state import TripState
from app.domain.visit_preferences import VisitPreferences
from app.services.activity_qualifier import ActivityQualifier
from app.services.intake import IntakeService
from app.services.requirement_extractor import RequirementExtractor
from app.services.specialist import SpecialistService
from app.tools.geo_tool import GeoLookupResult, GeoLookupTool
from app.tools.web_tool import WebSearchResult

from tests.fixtures.stub_chat_model import StubChatModel
from tests.fixtures.stub_search_backend import StubSearchBackend


class _StaticGeoTool(GeoLookupTool):
    def run(self, preferences: VisitPreferences) -> GeoLookupResult:
        return GeoLookupResult(
            normalized_area=preferences.city_or_area or "SoHo",
            display_name="SoHo, Manhattan",
            lat=40.7233,
            lon=-74.003,
            raw_query=preferences.city_or_area or "SoHo",
        )


def _canned_intake_extraction() -> RequirementExtraction:
    return RequirementExtraction(
        preferences=VisitPreferences(
            city_or_area="SoHo",
            visit_window="this weekend",
            dayparts=["evening"],
            interests=["art", "food"],
            budget=BudgetRange(min_amount=25, max_amount=75, currency="USD"),
            age=28,
            party_type="couple",
        ),
        requirements=[
            RequirementDraft(
                requirement_type="city_or_area",
                relation=RequirementRelation.REQUIRES,
                label="Target area",
                normalized_value="SoHo",
                source_text="visiting SoHo this weekend",
            )
        ],
    )


def _canned_qualification() -> ActivityQualification:
    return ActivityQualification(
        activities=[
            ActivityDraft(
                canonical_title="Evening Food & Art Crawl",
                description="Curated art+food experience in SoHo on Saturday evening.",
                city="SoHo",
                area="SoHo",
                category="editorial",
                date="this weekend",
                start_date=_date(2026, 4, 25),
                end_date=_date(2026, 4, 26),
                dayparts=["evening"],
                interest_tags=["art", "food"],
                estimated_cost_min=30,
                estimated_cost_max=60,
                cost_currency="USD",
                age_min=0,
                alcohol_served=False,
                family_friendly=True,
                accessibility_tags=["accessible"],
            ),
        ]
    )


def test_full_pipeline_with_stubbed_llm_produces_qualified_proposal() -> None:
    config = {
        "preference_schema": {
            "required_slots": [
                "city_or_area",
                "visit_window",
                "dayparts",
                "interests",
                "budget",
                "age",
                "party_type",
            ]
        },
        "workers": {
            "editorial_scout": {
                "category": "editorial",
                "query_prefix": "best things to do",
                "source_sites": ["timeout.com"],
                "max_results": 1,
            },
        },
    }

    intake_stub = StubChatModel()
    intake_stub.set_structured_response(RequirementExtraction, _canned_intake_extraction())
    extractor = RequirementExtractor(
        adapter=intake_stub,
        required_slots=config["preference_schema"]["required_slots"],
    )
    intake = IntakeService(config, extractor)

    qualifier_stub = StubChatModel()
    qualifier_stub.set_structured_response(ActivityQualification, _canned_qualification())
    search_backend = StubSearchBackend(
        [
            WebSearchResult(
                title="A SoHo Food + Art Crawl for Saturday Night",
                snippet="Guided food + gallery experience in SoHo.",
                url="https://timeout.com/soho-crawl",
                source_site="timeout.com",
            ),
        ]
    )
    specialist = SpecialistService(
        config,
        geo_lookup_tool=_StaticGeoTool(),
        activity_qualifier=ActivityQualifier(adapter=qualifier_stub),
        search_backend_factory=lambda _name: search_backend,
    )

    after_intake, intake_response = intake.apply_user_message(
        conversation_id="pipeline-e2e",
        state=TripState(),
        user_message="I'm visiting SoHo this weekend, want art and food in the evening, $25-75",
    )
    assert after_intake.handoff.ready is True, "intake must flip handoff after full extraction"
    assert after_intake.preferences.city_or_area == "SoHo"
    assert after_intake.preferences.budget.max_amount == 75
    assert "putting together" in intake_response.lower()

    final_state, proposal_text = specialist.execute(after_intake, "pipeline-e2e")
    assert final_state.proposal_summary is not None
    assert final_state.proposal_summary.activities, "specialist must return at least one qualified proposal"
    assert final_state.proposal_summary.activities[0].canonical_title == "Evening Food & Art Crawl"
    assert "qualified proposals" in proposal_text.lower()
    assert final_state.retrieval_jobs[0].activities_ingested >= 1
    # The stub-backed search was actually queried by the scout worker.
    assert search_backend.last_query is not None
