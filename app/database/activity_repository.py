from __future__ import annotations

from pyoxigraph import Literal, NamedNode, Quad

from app.database.store import UnifiedStore
from app.domain.activity import Activity
from app.domain.activity_query_filters import ActivityQueryFilters


_XSD_DATE = NamedNode("http://www.w3.org/2001/XMLSchema#date")


class ActivityRepository:
    _instance: "ActivityRepository | None" = None

    def __new__(cls) -> "ActivityRepository":
        if cls._instance is None:
            cls._instance = super().__new__(cls)
            cls._instance._store = UnifiedStore()
        return cls._instance

    def save_activity(self, activity: Activity) -> None:
        iri = self._store.iri(f"activity:{activity.id}")
        rdf_type = NamedNode("http://www.w3.org/1999/02/22-rdf-syntax-ns#type")
        ns = self._store

        # Hard fields (required): payload + conversation/ingest keys + city/area +
        # category + date + ageMin + two booleans. Everything else is optional.
        quads: list[Quad] = [
            Quad(iri, rdf_type, ns.predicate("Activity")),
            Quad(iri, ns.predicate("payload"), UnifiedStore.string_literal(activity.model_dump_json())),
            Quad(iri, ns.predicate("conversationId"), UnifiedStore.string_literal(activity.conversation_id)),
            Quad(iri, ns.predicate("ingestBatchId"), UnifiedStore.string_literal(activity.ingest_batch_id)),
            Quad(iri, ns.predicate("city"), UnifiedStore.string_literal(activity.city)),
            Quad(iri, ns.predicate("area"), UnifiedStore.string_literal(activity.area)),
            Quad(iri, ns.predicate("category"), UnifiedStore.string_literal(activity.category)),
            Quad(iri, ns.predicate("date"), UnifiedStore.string_literal(activity.date)),
            Quad(iri, ns.predicate("ageMin"), UnifiedStore.integer_literal(activity.age_min)),
            Quad(iri, ns.predicate("alcoholServed"), UnifiedStore.boolean_literal(activity.alcohol_served)),
            Quad(
                iri,
                ns.predicate("familyFriendly"),
                UnifiedStore.boolean_literal(bool(activity.family_friendly)),
            ),
        ]

        # Multi-valued tag predicates.
        for daypart in activity.dayparts:
            quads.append(Quad(iri, ns.predicate("daypart"), UnifiedStore.string_literal(daypart)))
        for tag in activity.interest_tags:
            quads.append(Quad(iri, ns.predicate("interestTag"), UnifiedStore.string_literal(tag)))
        for tag in activity.accessibility_tags:
            quads.append(Quad(iri, ns.predicate("accessibilityTag"), UnifiedStore.string_literal(tag)))

        # Provenance — link each source document by IRI.
        for source_id in activity.source_document_ids:
            source_iri = ns.iri(f"source:{source_id}")
            quads.append(Quad(iri, ns.predicate("derivedFrom"), source_iri))

        # Cost triples — strict XSD types so FILTER math works.
        if activity.estimated_cost_min is not None:
            quads.append(
                Quad(iri, ns.predicate("estimatedCostMin"), UnifiedStore.double_literal(activity.estimated_cost_min))
            )
        if activity.estimated_cost_max is not None:
            quads.append(
                Quad(iri, ns.predicate("estimatedCostMax"), UnifiedStore.double_literal(activity.estimated_cost_max))
            )
        if activity.cost_currency:
            quads.append(Quad(iri, ns.predicate("costCurrency"), UnifiedStore.string_literal(activity.cost_currency)))

        # Optional scheduling/placement triples.
        if activity.start_date is not None:
            quads.append(
                Quad(
                    iri,
                    ns.predicate("startDate"),
                    Literal(activity.start_date.isoformat(), datatype=_XSD_DATE),
                )
            )
        if activity.end_date is not None:
            quads.append(
                Quad(
                    iri,
                    ns.predicate("endDate"),
                    Literal(activity.end_date.isoformat(), datatype=_XSD_DATE),
                )
            )
        if activity.start_time:
            quads.append(Quad(iri, ns.predicate("startTime"), UnifiedStore.string_literal(activity.start_time)))
        if activity.end_time:
            quads.append(Quad(iri, ns.predicate("endTime"), UnifiedStore.string_literal(activity.end_time)))
        if activity.indoor_outdoor:
            quads.append(
                Quad(iri, ns.predicate("indoorOutdoor"), UnifiedStore.string_literal(activity.indoor_outdoor.lower()))
            )
        if activity.lat is not None:
            quads.append(Quad(iri, ns.predicate("lat"), UnifiedStore.double_literal(activity.lat)))
        if activity.lon is not None:
            quads.append(Quad(iri, ns.predicate("lon"), UnifiedStore.double_literal(activity.lon)))

        self._store.add_quads(quads)

    def query_activities(self, filters: ActivityQueryFilters) -> list[Activity]:
        """Run the filtered activity lookup against the graph store.

        Date filtering has two modes, chosen by precedence:

          1. ``parsed_visit_window`` present → strict overlap. The activity's
             ``:startDate`` / ``:endDate`` triples must form a span that
             intersects the window, enforced as
             ``startDate <= window.end AND endDate >= window.start``.
             Activities without both date triples are silently dropped.
          2. ``parsed_visit_window`` absent, ``visit_window`` present →
             free-text fallback. A case-insensitive ``CONTAINS`` over the raw
             ``:date`` literal (e.g. matching ``"weekend"`` against the stored
             string). This is coarse and exists for drafts where the caller
             never parsed the window into a ``DateRange``.
          3. Neither present → no date narrowing beyond the hard requirement
             that every matched activity has a ``:date`` triple at all.

        Returns activities as fully-materialized :class:`Activity` models by
        decoding the ``:payload`` JSON triple attached at ``save_activity``
        time.
        """
        ns = self._store.ns
        safe = UnifiedStore.safe_literal
        batch_literal = safe(filters.ingest_batch_id)

        # :date is a HARD requirement — no date, no result.
        clauses: list[str] = [
            f'?activity a :Activity ; :payload ?payload ; :ingestBatchId "{batch_literal}" ; :date ?date .',
        ]
        filter_clauses: list[str] = []

        if filters.parsed_visit_window is not None:
            visit_start = filters.parsed_visit_window.start.isoformat()
            visit_end = filters.parsed_visit_window.end.isoformat()
            clauses.append("?activity :startDate ?startDate .")
            clauses.append("?activity :endDate ?endDate .")
            filter_clauses.append(
                f'FILTER(?startDate <= "{visit_end}"^^xsd:date && ?endDate >= "{visit_start}"^^xsd:date)'
            )
        elif filters.visit_window:
            window_literal = safe(filters.visit_window.lower())
            filter_clauses.append(
                f'FILTER(CONTAINS(LCASE(STR(?date)), "{window_literal}"))'
            )

        if filters.city_or_area:
            city_literal = safe(filters.city_or_area.lower())
            clauses.append("?activity :city ?city .")
            filter_clauses.append(f'FILTER(CONTAINS(LCASE(STR(?city)), "{city_literal}"))')

        if filters.budget_max_amount is not None:
            clauses.append("?activity :estimatedCostMax ?estimatedCostMax .")
            filter_clauses.append(f"FILTER(?estimatedCostMax <= {float(filters.budget_max_amount)})")

        if filters.age is not None:
            clauses.append("?activity :ageMin ?ageMin .")
            filter_clauses.append(f"FILTER(?ageMin <= {int(filters.age)})")

        if filters.family_friendly is True:
            clauses.append("?activity :familyFriendly true .")

        if filters.dayparts:
            clauses.append("?activity :daypart ?daypart .")
            filter_clauses.append(f"FILTER(LCASE(STR(?daypart)) IN ({self._sparql_string_list(filters.dayparts)}))")

        if filters.interests:
            clauses.append("?activity :interestTag ?interestTag .")
            filter_clauses.append(f"FILTER(LCASE(STR(?interestTag)) IN ({self._sparql_string_list(filters.interests)}))")

        if filters.accessibility_tags:
            clauses.append("?activity :accessibilityTag ?accessibilityTag .")
            filter_clauses.append(
                f"FILTER(LCASE(STR(?accessibilityTag)) IN ({self._sparql_string_list(filters.accessibility_tags)}))"
            )

        for term in filters.hard_excludes:
            filter_clauses.append(self._structural_exclude_filter(term))

        query = f"""
        PREFIX : <{ns}>
        PREFIX xsd: <http://www.w3.org/2001/XMLSchema#>
        SELECT DISTINCT ?payload WHERE {{
            {' '.join(clauses)}
            {' '.join(filter_clauses)}
        }}
        """
        return [Activity.model_validate_json(row["payload"].value) for row in self._store.query(query)]

    def activities_for_conversation(self, conversation_id: str) -> list[Activity]:
        literal = UnifiedStore.safe_literal(conversation_id)
        query = f"""
        PREFIX : <{self._store.ns}>
        SELECT ?payload WHERE {{
            ?activity a :Activity ;
                      :conversationId "{literal}" ;
                      :payload ?payload .
        }}
        """
        return [Activity.model_validate_json(row["payload"].value) for row in self._store.query(query)]

    # ----- private helpers -----

    @staticmethod
    def _sparql_string_list(values: list[str]) -> str:
        escaped = [f'"{UnifiedStore.safe_literal(value.lower())}"' for value in values]
        return ", ".join(escaped)

    @staticmethod
    def _structural_exclude_filter(term: str) -> str:
        lowered = UnifiedStore.safe_literal(term.lower())
        return (
            f'FILTER NOT EXISTS {{ ?activity :category ?excludedCategory . '
            f'FILTER(LCASE(STR(?excludedCategory)) = "{lowered}") }} '
            f'FILTER NOT EXISTS {{ ?activity :interestTag ?excludedInterest . '
            f'FILTER(LCASE(STR(?excludedInterest)) = "{lowered}") }} '
            f'FILTER NOT EXISTS {{ ?activity :accessibilityTag ?excludedAccess . '
            f'FILTER(LCASE(STR(?excludedAccess)) = "{lowered}") }}'
        )
