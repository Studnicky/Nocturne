"""Scout query-string assembly.

Central place for composing the search string that each scout worker fans out
with. The historical implementation lives on ``SpecialistService.build_worker_query``
and does naive f-string concatenation — that leaves double spaces when any
component is empty and does no normalization. This module owns the cleaner
version; the specialist service should migrate to it.

TODO(handover): swap ``SpecialistService.build_worker_query`` to delegate to
``ScoutQueryBuilder.build``. Left in place for the next agent since
``app/services/specialist.py`` is off-limits in the current workstream.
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
        worker_config: dict,
        preferences: VisitPreferences,
        geo_result: GeoLookupResult,
        requirements: Iterable[RequirementEntity],
    ) -> str:
        """Compose the cleaned search string.

        - Joins non-empty components with single spaces.
        - Collapses any incidental double whitespace.
        - Lowercases the final string for stability across backends.
        - Quotes excluded terms so the ``-"term"`` operator survives.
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
