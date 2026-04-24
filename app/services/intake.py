from __future__ import annotations

from app.domain.agent_role import AgentRole
from app.domain.handoff_state import HandoffState
from app.domain.requirement_entity import RequirementEntity
from app.domain.requirement_relation import RequirementRelation
from app.domain.trip_state import TripState
from app.domain.visit_preferences import VisitPreferences
from app.services.requirement_extractor import RequirementExtractor


DEFAULT_QUESTION_MAP: dict[str, str] = {
    "city_or_area": "Which city or area should I focus on?",
    "visit_window": "What part of your trip should I plan for?",
    "dayparts": "What times of day do you want ideas for?",
    "interests": "What kinds of things do you want to do?",
    "budget": "What budget range should I target per person? Please give me a numeric range and currency.",
    "age": "What is the traveller's age? (needed to filter age-restricted venues)",
    "party_type": "Who are you travelling with? (solo, couple, family with kids, group of friends, etc.)",
}


class IntakeService:
    """Concierge intake: merge user utterances into TripState + decide handoff."""

    def __init__(self, config: dict, requirement_extractor: RequirementExtractor) -> None:
        preference_schema = config.get("preference_schema", {})
        question_map = preference_schema.get("question_map", {})
        self.question_map = {**DEFAULT_QUESTION_MAP, **question_map}
        self.requirement_extractor = requirement_extractor

    def apply_user_message(self, *, conversation_id: str, state: TripState, user_message: str) -> tuple[TripState, str]:
        """Extract preferences from the user message, update TripState, and return
        either a follow-up question (if slots remain) or a handoff confirmation."""
        preferences, requirements, missing_slots = self.requirement_extractor.extract(
            conversation_id=conversation_id,
            current_preferences=state.preferences,
            user_message=user_message,
        )
        preferences.is_complete = not missing_slots

        updated_state = state.model_copy(deep=True)
        updated_state.preferences = preferences
        updated_state.requirements = self._merge_requirements(updated_state.requirements, requirements)
        self._propagate_exclude_requirements(updated_state)
        self._filter_age_restricted_interests(updated_state)
        updated_state.handoff = HandoffState(
            ready=not missing_slots,
            triggered_by=AgentRole.CONCIERGE_INTAKE if not missing_slots else None,
            missing_slots=missing_slots,
            normalized_preferences=updated_state.preferences.model_copy(deep=True),
            specialist_brief=self._build_specialist_brief(updated_state.preferences, updated_state.requirements) if not missing_slots else None,
        )
        updated_state.validation_error = None

        if missing_slots:
            return updated_state, self._build_follow_up_question(missing_slots[0], updated_state.preferences)
        return updated_state, self._build_handoff_confirmation(updated_state.handoff.specialist_brief or "")

    def _propagate_exclude_requirements(self, trip_state: TripState) -> None:
        """Merge EXCLUDES requirement normalized_values into preferences.hard_excludes
        so the SPARQL gate can honor intake-derived exclusions without the caller
        having to also set hard_excludes explicitly."""
        existing = {term.lower() for term in trip_state.preferences.hard_excludes}
        for requirement in trip_state.requirements:
            if requirement.relation != RequirementRelation.EXCLUDES:
                continue
            value = requirement.normalized_value.strip().lower()
            if value and value not in existing:
                trip_state.preferences.hard_excludes.append(requirement.normalized_value.strip())
                existing.add(value)

    def _filter_age_restricted_interests(self, trip_state: TripState) -> None:
        """Silently drop alcohol-related interests from preferences and add them to
        hard_excludes when the user's stated age is under the legal drinking age.
        Don't reject the turn — just quietly exclude those results downstream."""
        age = trip_state.preferences.age
        if age is None or age >= 21:
            return
        alcohol_terms = {"pub", "pubs", "bar", "bars", "nightclub", "nightclubs", "drinks", "liquor", "beer", "wine", "cocktails", "cocktail"}
        kept_interests: list[str] = []
        dropped: set[str] = set()
        for interest in trip_state.preferences.interests:
            if interest.strip().lower() in alcohol_terms:
                dropped.add(interest.strip().lower())
                continue
            kept_interests.append(interest)
        if not dropped:
            return
        trip_state.preferences.interests = kept_interests
        existing = {term.lower() for term in trip_state.preferences.hard_excludes}
        for term in dropped:
            if term not in existing:
                trip_state.preferences.hard_excludes.append(term)
                existing.add(term)

    def _build_follow_up_question(self, slot: str, preferences: VisitPreferences) -> str:
        question = self.question_map.get(slot, f"Can you clarify {slot.replace('_', ' ')}?")
        known_context = []
        if preferences.city_or_area:
            known_context.append(f"area: {preferences.city_or_area}")
        if preferences.interests:
            known_context.append(f"interests: {', '.join(preferences.interests)}")
        if preferences.budget:
            minimum = preferences.budget.min_amount
            maximum = preferences.budget.max_amount
            known_context.append(f"budget: {minimum}-{maximum} {preferences.budget.currency}")
        if not known_context:
            return question
        return f"I've normalized {'; '.join(known_context)}. {question}"

    def _build_handoff_confirmation(self, specialist_brief: str) -> str:
        return f"I have enough to hand this off. Specialist brief: {specialist_brief}"

    def _build_specialist_brief(self, preferences: VisitPreferences, requirements: list[RequirementEntity]) -> str:
        requirement_labels = ", ".join(
            f"{requirement.relation.value}:{requirement.normalized_value}"
            for requirement in requirements[:8]
        )
        return (
            f"Plan things to do in {preferences.city_or_area} during {preferences.visit_window}. "
            f"Dayparts: {', '.join(preferences.dayparts)}. "
            f"Interests: {', '.join(preferences.interests)}. "
            f"Requirements: {requirement_labels}."
        )

    def _merge_requirements(
        self,
        existing_requirements: list[RequirementEntity],
        new_requirements: list[RequirementEntity],
    ) -> list[RequirementEntity]:
        existing_keys = {
            (requirement.requirement_type, requirement.relation.value, requirement.normalized_value.lower())
            for requirement in existing_requirements
        }
        merged = list(existing_requirements)
        for requirement in new_requirements:
            key = (
                requirement.requirement_type,
                requirement.relation.value,
                requirement.normalized_value.lower(),
            )
            if key in existing_keys:
                continue
            existing_keys.add(key)
            merged.append(requirement)
        return merged
