from __future__ import annotations

import datetime
import logging
from typing import Any
from uuid import uuid4

from langchain_core.language_models.chat_models import BaseChatModel
from langchain_core.messages import HumanMessage, SystemMessage

from app.domain.llm_error import LLMErrorClassifier, LLMInvocationError
from app.domain.requirement_draft import RequirementDraft
from app.domain.requirement_entity import RequirementEntity
from app.domain.requirement_extraction import RequirementExtraction
from app.domain.requirement_relation import RequirementRelation
from app.domain.visit_preferences import VisitPreferences


logger = logging.getLogger(__name__)


class RequirementExtractor:
    """LLM-backed extractor that parses a user message into preferences + requirements."""

    def __init__(self, *, adapter: BaseChatModel | None, required_slots: list[str], max_attempts: int = 1) -> None:
        self.adapter = adapter
        self.required_slots = required_slots
        self.max_attempts = max(1, max_attempts)
        # Raw LangChain response metadata (provider-shaped blob) kept for token accounting.
        self.last_response_metadata: dict[str, Any] = {}

    def extract(
        self,
        *,
        conversation_id: str,
        current_preferences: VisitPreferences,
        user_message: str,
    ) -> tuple[VisitPreferences, list[RequirementEntity], list[str]]:
        """Merge `user_message` into `current_preferences` via the LLM and return
        `(merged_preferences, new_requirement_entities, still_missing_slot_names)`."""
        extraction = self._run_extraction(current_preferences=current_preferences, user_message=user_message)
        preferences = self._merge_preferences(current_preferences, extraction.preferences)
        missing_slots = self._compute_missing_slots(preferences)
        requirements = [
            RequirementEntity(
                id=str(uuid4()),
                requirement_type=draft.requirement_type,
                relation=draft.relation,
                label=draft.label,
                normalized_value=draft.normalized_value,
                source_text=draft.source_text,
                confidence=draft.confidence,
                conversation_id=conversation_id,
            )
            for draft in extraction.requirements
        ]
        return preferences, requirements, missing_slots

    def _run_extraction(self, *, current_preferences: VisitPreferences, user_message: str) -> RequirementExtraction:
        if self.adapter is None:
            return self._fallback_extraction(user_message=user_message)

        today_iso = datetime.date.today().isoformat()
        missing_slots_now = self._compute_missing_slots(current_preferences)
        ask_age = "age" in missing_slots_now
        ask_party = "party_type" in missing_slots_now
        followup_hint_parts: list[str] = []
        if ask_age:
            followup_hint_parts.append("age (integer years — required before handoff so 21+ venues can be gated)")
        if ask_party:
            followup_hint_parts.append("party_type (solo / couple / family with kids / group of friends / etc.)")
        followup_hint = (
            f"\nSTILL MISSING — surface these explicitly when asking the user: {', '.join(followup_hint_parts)}."
            if followup_hint_parts
            else ""
        )

        prompt = f"""Extract visit preferences from one user message. Fill every field the user states.

Today's date (use for relative date parsing): {today_iso}

Example. User: "Visiting SoHo this weekend, art and food in the evening, budget $25-75, I'm 28, travelling with my partner"
Output:
{{"preferences":{{"city_or_area":"SoHo","visit_window":"this weekend","parsed_visit_window":{{"start":"2026-04-25","end":"2026-04-26"}},"dayparts":["evening"],"interests":["art","food"],"budget":{{"min_amount":25,"max_amount":75,"currency":"USD"}},"age":28,"party_type":"couple"}},"requirements":[{{"requirement_type":"city_or_area","relation":"requires","label":"SoHo","normalized_value":"SoHo","source_text":"visiting SoHo","confidence":0.95}}]}}

Rules:
- budget: numeric object, never "$$" strings.
- dayparts: morning/afternoon/evening/night.
- interests: one-word tags like "art", "food", "music".
- age: integer years (required). party_type: short phrase (solo, couple, family with kids, group of friends, etc.).
- Don't null fields the user stated.

CRITICAL — DATE NORMALIZATION:
- Whenever `visit_window` is populated (either stated now or already merged), ALWAYS emit
  `parsed_visit_window` as {{"start":"YYYY-MM-DD","end":"YYYY-MM-DD"}} using today's date
  ({today_iso}) as the reference point.
- "this weekend" → the upcoming Saturday through Sunday.
- "next Tuesday" → the exact ISO date of next Tuesday.
- "next week" → the following Monday through Sunday.
- Single-day windows use start == end.
- Date ranges like "April 26 to April 28" → {{"start":"2026-04-26","end":"2026-04-28"}}.
- If visit_window is truly un-parseable, leave parsed_visit_window null; otherwise always populate it.{followup_hint}

Current merged preferences: {current_preferences.model_dump_json()}
Required slots: {", ".join(self.required_slots)}"""
        last_error: Exception | None = None
        provider = getattr(self.adapter, "_llm_type", lambda: "unknown")() if callable(getattr(self.adapter, "_llm_type", None)) else "unknown"
        model = getattr(self.adapter, "model", None) or getattr(self.adapter, "model_name", "unknown")
        for attempt in range(self.max_attempts):
            try:
                structured_adapter = self.adapter.with_structured_output(RequirementExtraction, include_raw=True)
                result = structured_adapter.invoke(
                    [
                        SystemMessage(content=prompt),
                        HumanMessage(content=user_message),
                    ]
                )
                raw = result.get("raw") if isinstance(result, dict) else None
                if raw is not None and getattr(raw, "response_metadata", None):
                    self.last_response_metadata = dict(raw.response_metadata)
                    if getattr(raw, "usage_metadata", None):
                        self.last_response_metadata["usage_metadata"] = dict(raw.usage_metadata)
                parsed = result.get("parsed") if isinstance(result, dict) else result
                if parsed is None:
                    raise ValueError("structured extraction produced no parsed object")
                return parsed
            except LLMInvocationError:
                raise
            except Exception as error:
                last_error = error
                logger.warning("intake LLM attempt %s/%s failed: %s: %s", attempt + 1, self.max_attempts, type(error).__name__, str(error)[:200])
        if last_error is not None:
            classified = LLMErrorClassifier.classify(error=last_error, provider=str(provider), model=str(model))
            if classified.reason.name == "QUOTA_EXHAUSTED" and classified.retry_after_seconds and classified.retry_after_seconds <= 10:
                import time
                logger.info("intake honoring retry_after=%ss and retrying once", classified.retry_after_seconds)
                time.sleep(classified.retry_after_seconds + 0.5)
                try:
                    structured_adapter = self.adapter.with_structured_output(RequirementExtraction, include_raw=True)
                    result = structured_adapter.invoke([SystemMessage(content=prompt), HumanMessage(content=user_message)])
                    parsed = result.get("parsed") if isinstance(result, dict) else result
                    if parsed is not None:
                        return parsed
                except Exception as retry_error:
                    raise LLMErrorClassifier.classify(error=retry_error, provider=str(provider), model=str(model))
            raise classified
        return self._fallback_extraction(user_message=user_message)

    def _compute_missing_slots(self, preferences: VisitPreferences) -> list[str]:
        missing_slots: list[str] = []
        for slot in self.required_slots:
            value = getattr(preferences, slot)
            if value is None:
                missing_slots.append(slot)
                continue
            if isinstance(value, list) and not value:
                missing_slots.append(slot)
        return missing_slots

    def _fallback_extraction(self, *, user_message: str) -> RequirementExtraction:
        unknown_requirement = RequirementDraft(
            requirement_type="semantic_requirement",
            relation=RequirementRelation.UNKNOWN,
            label="Unresolved user requirement",
            normalized_value=user_message.strip(),
            source_text=user_message.strip(),
            confidence=0.0,
        )
        return RequirementExtraction(requirements=[unknown_requirement], missing_slots=list(self.required_slots))

    def _merge_preferences(
        self,
        current_preferences: VisitPreferences,
        extracted_preferences: VisitPreferences,
    ) -> VisitPreferences:
        merged_payload = current_preferences.model_dump()
        extracted_payload = extracted_preferences.model_dump()
        for key, value in extracted_payload.items():
            if value is None:
                continue
            if isinstance(value, list) and not value:
                continue
            merged_payload[key] = value
        return VisitPreferences.model_validate(merged_payload)
