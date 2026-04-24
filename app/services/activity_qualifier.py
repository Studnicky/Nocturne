from __future__ import annotations

import logging
from typing import Any
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.domain.activity import Activity
from app.domain.activity_qualification import ActivityQualification
from app.domain.llm_error import LLMErrorClassifier, LLMInvocationError
from app.domain.source_document import SourceDocument
from app.domain.visit_preferences import VisitPreferences


LEGAL_DRINKING_AGE = 21

logger = logging.getLogger(__name__)


class ActivityQualifier:
    """LLM-backed qualifier that turns a raw SourceDocument into typed Activity rows."""

    def __init__(self, *, adapter: BaseChatModel | None, max_attempts: int = 1) -> None:
        self.adapter = adapter
        self.max_attempts = max(1, max_attempts)
        # Raw LangChain response metadata (provider-shaped blob) kept for token accounting.
        self.last_response_metadata: dict[str, Any] = {}

    def qualify(
        self,
        *,
        source_document: SourceDocument,
        preferences: VisitPreferences,
        worker_category: str,
        conversation_id: str,
        ingest_batch_id: str,
    ) -> list[Activity]:
        """Run the qualification LLM over `source_document` and return Activity rows
        that pass the hard date + legal-drinking-age gates (malformed drafts dropped)."""
        qualification = self._run_qualification(
            source_document=source_document,
            preferences=preferences,
            worker_category=worker_category,
        )
        activities: list[Activity] = []
        for draft in qualification.activities:
            if draft.start_date is None or draft.end_date is None:
                logger.info(
                    "qualifier dropping draft %r — missing start_date/end_date (hard gate)",
                    draft.canonical_title,
                )
                continue
            if not draft.date or not str(draft.date).strip():
                logger.info("qualifier dropping draft %r — missing date fallback string", draft.canonical_title)
                continue
            enforced_age_min = max(draft.age_min, LEGAL_DRINKING_AGE) if draft.alcohol_served else draft.age_min
            activities.append(
                Activity(
                    id=str(uuid4()),
                    canonical_title=draft.canonical_title,
                    description=draft.description,
                    city=draft.city,
                    area=draft.area,
                    category=draft.category,
                    date=draft.date,
                    start_date=draft.start_date,
                    end_date=draft.end_date,
                    start_time=draft.start_time,
                    end_time=draft.end_time,
                    dayparts=draft.dayparts,
                    interest_tags=draft.interest_tags,
                    estimated_cost_min=draft.estimated_cost_min,
                    estimated_cost_max=draft.estimated_cost_max,
                    cost_currency=draft.cost_currency,
                    age_min=enforced_age_min,
                    alcohol_served=draft.alcohol_served,
                    family_friendly=draft.family_friendly,
                    accessibility_tags=draft.accessibility_tags,
                    indoor_outdoor=draft.indoor_outdoor,
                    lat=draft.lat,
                    lon=draft.lon,
                    rating=draft.rating,
                    popularity=draft.popularity,
                    editorial_score=draft.editorial_score,
                    distance_from_anchor_km=None,
                    source_id=source_document.id,
                    source_document_ids=[source_document.id],
                    ingest_batch_id=ingest_batch_id,
                    conversation_id=conversation_id,
                )
            )
        return activities

    def _run_qualification(
        self,
        *,
        source_document: SourceDocument,
        preferences: VisitPreferences,
        worker_category: str,
    ) -> ActivityQualification:
        if self.adapter is None:
            return ActivityQualification()

        prompt = f"""
You are a retrieval qualification agent.

Take the raw source document and produce only fully qualified activity entities.
Every activity must map cleanly onto the event schema fields.
Do not invent unsupported facts.
If the document is not actually an activity recommendation, return an empty list.

HARD DATE REQUIREMENT (structured): Every activity MUST have BOTH
`start_date` and `end_date` populated as ISO YYYY-MM-DD dates. These are the
fields the SPARQL date-range gate uses — drafts missing either are rejected.
  - Single-day event: start_date == end_date.
  - Multi-day event: start_date is the first day, end_date is the last day.
  - Recurring event: emit the NEAREST UPCOMING occurrence only.
  - If the source gives only a relative phrase (e.g. "this weekend") resolve
    it to concrete ISO dates using the user's `parsed_visit_window` when
    present, otherwise drop the draft.
Also populate the `date` field as a human-readable fallback string (e.g.
"2026-04-26", "2026-04-26/2026-04-28", "Saturday, April 26"). Activities
without a clear date in the source MUST be dropped — do not emit them. A
pretty title with no date is worse than nothing because it cannot be time-gated.

Worker category: {worker_category}
User preferences:
{preferences.model_dump_json()}
"""
        last_error: Exception | None = None
        provider = getattr(self.adapter, "_llm_type", lambda: "unknown")() if callable(getattr(self.adapter, "_llm_type", None)) else "unknown"
        model = getattr(self.adapter, "model", None) or getattr(self.adapter, "model_name", "unknown")
        for attempt in range(self.max_attempts):
            try:
                structured_adapter = self.adapter.with_structured_output(ActivityQualification, include_raw=True)
                result = structured_adapter.invoke(
                    [
                        SystemMessage(content=prompt),
                        HumanMessage(content=source_document.raw_text),
                    ]
                )
                raw = result.get("raw") if isinstance(result, dict) else None
                if raw is not None and getattr(raw, "response_metadata", None):
                    self.last_response_metadata = dict(raw.response_metadata)
                    if getattr(raw, "usage_metadata", None):
                        self.last_response_metadata["usage_metadata"] = dict(raw.usage_metadata)
                parsed = result.get("parsed") if isinstance(result, dict) else result
                if parsed is None:
                    raise ValueError("structured qualification produced no parsed object")
                return parsed
            except LLMInvocationError:
                raise
            except Exception as error:
                last_error = error
                logger.warning("qualifier LLM attempt %s/%s failed for %s: %s: %s", attempt + 1, self.max_attempts, source_document.source_site, type(error).__name__, str(error)[:200])
        if last_error is not None:
            classified = LLMErrorClassifier.classify(error=last_error, provider=str(provider), model=str(model))
            if classified.reason.name == "QUOTA_EXHAUSTED" and classified.retry_after_seconds and classified.retry_after_seconds <= 10:
                import time
                logger.info("qualifier honoring retry_after=%ss", classified.retry_after_seconds)
                time.sleep(classified.retry_after_seconds + 0.5)
                try:
                    structured_adapter = self.adapter.with_structured_output(ActivityQualification, include_raw=True)
                    result = structured_adapter.invoke([SystemMessage(content=prompt), HumanMessage(content=source_document.raw_text)])
                    parsed = result.get("parsed") if isinstance(result, dict) else result
                    if parsed is not None:
                        return parsed
                except Exception as retry_error:
                    raise LLMErrorClassifier.classify(error=retry_error, provider=str(provider), model=str(model))
            raise classified
        return ActivityQualification()
