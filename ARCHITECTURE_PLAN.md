# Current Architecture

A description of what the running system looks like today, not a plan.

## Request path

```
POST /conversations/{id}/messages
        │
        ▼
 ┌──────────────────┐        handoff.ready=false
 │ concierge_intake │────────────────────────────► END (reply to user, ask follow-up)
 └────────┬─────────┘
          │ handoff.ready=true
          ▼
 ┌──────────────────┐
 │  specialist_plan │   (geo lookup + RetrievalPlan + ingest_batch_id)
 └────────┬─────────┘
          │ Send(per selected worker)
          │
   ┌──────┼───────┬──────────────┬─────────────────────┬──────────────────┐
   ▼      ▼       ▼              ▼                     ▼                  ▼
event_  venue_  editorial_  anthropic_web_       gemini_web_          (proposal_specialist
scout   scout   scout       scout                scout                 fallback if plan empty)
   │      │       │              │                     │
   └──────┴───────┴───── each runs ScoutGraph ─────────┘
                                 │
                                 ▼
                        ┌──────────────────┐
                        │ proposal_        │   (SPARQL hard gates → rank → ProposalSet)
                        │ specialist       │
                        └────────┬─────────┘
                                 ▼
                                END (reply to user with proposals)
```

## Nodes (parent graph)

- `concierge_intake` — `IntakeService.apply_user_message`. Extracts `RequirementEntity` set, normalizes into `VisitPreferences`, decides `HandoffState.ready`. Emits assistant reply. Persists new requirements as triples.
- `specialist_plan` — `SpecialistService.prepare` (geo lookup) then `SpecialistService.build_plan` (inspects preferences + `hard_excludes`, selects worker nodes, assigns `ingest_batch_id`).
- `{worker_name}` per entry in `config.workers` — each is a `ScoutGraph.invoke(WorkerState)` call.
- `proposal_specialist` — `SpecialistService.finalize`. Runs `RAGService.retrieve_activities_for_preferences` with hard SPARQL gates against the current `ingest_batch_id`, ranks survivors, builds `ProposalSet`, emits assistant reply.

## State channels (`AgentState`)

- `messages: list[BaseMessage]` (append reducer) — conversation transcript seen by the graph.
- `state: TripState` (replace reducer) — `preferences`, `requirements`, `handoff`, `retrieval_plan`, `retrieval_jobs`, `sources_hit`, `ingest_batch_id`, `proposal_summary`, `validation_error`.
- `conversation_id: str` — stable across the turn.
- `response_agent: AgentRole | None` — which public agent owns the final assistant message.
- `geo_result: GeoLookupResult | None` (last-wins reducer) — normalized area from Nominatim.
- `worker_results: list[RetrievalJob]` (append reducer) — fan-in buffer for the specialist.

## ScoutGraph subgraph

One compiled instance per selected worker, invoked inside the worker node:

```
build_query → search → fetch → qualify → aggregate → END
```

- `build_query` — composes `<query_prefix> <interests> <dayparts> in <area> <visit_window>` plus required/excluded requirement terms.
- `search` — dispatches to the configured `search_backend` (`ddg` / `anthropic` / `gemini`). Returns `WebSearchResult[]`.
- `fetch` — `PageFetcher` pulls raw page text for each hit; persists `SourceDocument` with `:contentHash`, `:httpStatus`, `:rawText`, `:derivedFrom`-able provenance.
- `qualify` — `ActivityQualifier` calls the specialist LLM with structured output against each source's raw text. Promotes `ActivityDraft` → `Activity` with `:derivedFrom` edges. Alcohol → `age_min ≥ 21` clamped at this stage. LLM failures surface as typed `LLMInvocationError`.
- `aggregate` — rolls up per-scout `RetrievalJob` with status (`SUCCEEDED` / `PARTIAL` / `FAILED`), query, source_site, error. Parent graph fan-in reads these off `worker_results`.

## Storage

- Oxigraph on `${OXIGRAPH_PATH:-/app/oxigraph-data}` (bind-mounted volume). Holds `:Conversation`, `:Message`, `:AgentUsage`, `:RequirementEntity`, `:SourceDocument`, `:Activity`, plus `:derivedFrom` and `:hasUsage` edges.
- PROV-O ND-JSON in `${LOGS_DIR:-/app/logs}/<conversation_id>/<request_id>.ndjson`. One `prov:Activity` per graph node execution, with input/output/annotations.
