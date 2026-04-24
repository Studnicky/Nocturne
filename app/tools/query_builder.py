"""Scout query-string assembly.

Central place for composing the search string that each scout worker fans out
with. ``SpecialistService.build_worker_query`` delegates here — this module
owns the canonical normalization (single spaces, lowercase, quoted exclude
operator). Keep backend-specific quirks out of here; this stays neutral.
"""
from __future__ import annotations

import re
from typing import Iterable

from app.domain.requirement_entity import RequirementEntity
from app.domain.requirement_relation import RequirementRelation
from app.domain.visit_preferences import VisitPreferences
from app.tools.geo_tool import GeoLookupResult


_WHITESPACE = re.compile(r"\s+")


class ScoutQueryBuilder:
    """Assembles a scout-worker search query from plan inputs.

    Private constructor — use the static ``build`` factory. Keeping the type
    namespaced on a class rather than exposing a free helper lets future
    variants (locale-aware, backend-specific) grow on the same surface.
    """

    def __init__(self) -> None:  # pragma: no cover — static-only class
        raise RuntimeError("ScoutQueryBuilder is static-only; call ScoutQueryBuilder.build(...)")

    @staticmethod
    def build(
        *,
        worker_config: dict,
        preferences: VisitPreferences,
        geo_result: GeoLookupResult,
        requirements: Iterable[RequirementEntity],
    ) -> str:
        """Compose the cleaned search string handed to each scout backend.

        Components, in order: worker's ``query_prefix`` (defaulting to
        "things to do"), user ``interests``, ``dayparts``, ``in <area>`` (taken
        from ``preferences.city_or_area`` or the geo lookup's normalized area),
        ``visit_window``, positive requirement terms (``REQUIRES`` /
        ``PREFERS``), then excluded terms as ``-"term"`` for backends that
        honour DuckDuckGo-style negation.

        Normalization rules:
          - Empty components are skipped so joins never leave double spaces.
          - Any incidental internal whitespace runs are collapsed to single
            spaces.
          - The final string is lowercased for stability — backends differ in
            case sensitivity and downstream diffing/caching benefits from a
            canonical shape.
          - Exclude terms are quoted so the ``-"term"`` operator survives
            tokenization by backends that split on whitespace.
        """
        requirement_list = list(requirements)
        query_prefix = str(worker_config.get("query_prefix", "things to do")).strip()
        interests = " ".join(preferences.interests).strip() if preferences.interests else "things to do"
        dayparts = " ".join(preferences.dayparts).strip()
        visit_window = (preferences.visit_window or "").strip()
        target_area = (preferences.city_or_area or geo_result.normalized_area or "").strip()

        requires_terms = " ".join(
            requirement.normalized_value.strip()
            for requirement in requirement_list
            if requirement.relation in {RequirementRelation.REQUIRES, RequirementRelation.PREFERS}
            and requirement.normalized_value.strip()
        ).strip()

        excludes_terms = " ".join(
            f'-"{requirement.normalized_value.strip()}"'
            for requirement in requirement_list
            if requirement.relation == RequirementRelation.EXCLUDES
            and requirement.normalized_value.strip()
        ).strip()

        components: list[str] = []
        if query_prefix:
            components.append(query_prefix)
        if interests:
            components.append(interests)
        if dayparts:
            components.append(dayparts)
        if target_area:
            components.append(f"in {target_area}")
        if visit_window:
            components.append(visit_window)
        if requires_terms:
            components.append(requires_terms)
        if excludes_terms:
            components.append(excludes_terms)

        joined = " ".join(components)
        collapsed = _WHITESPACE.sub(" ", joined).strip()
        return collapsed.lower()
