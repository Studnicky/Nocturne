# Nocturne Requirements

Status legend: ✅ built · ⚠️ partial · 🔄 in progress · ❌ not started

## 1. Product Goal

Nocturne is a FastAPI service for planning things to do in a city during a visit.

The target user flow is:
1. A user asks for things to do in an area.
2. An intake agent gathers and confirms structured visit preferences.
3. A specialist agent takes over once enough information is collected.
4. The specialist dispatches multiple scout workers to retrieve evidence from the real internet using source-appropriate scrapers and tools.
5. Scout outputs are normalized into an Oxigraph graph with provenance.
6. User preferences are applied as hard SPARQL gates.
7. The specialist returns proposals that match the user's ask, with source-aware reasoning.

## 2. Alignment With The PDF

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 2.1 | Two public conversational agents | ✅ | `concierge_intake` + `proposal_specialist` in `config/agents_config.yaml`. Scouts are specialist-owned workers, not public agents. | — |
| 2.2 | Explicit inspectable handoff | ✅ | `HandoffState{ready, triggered_by, missing_slots, normalized_preferences, specialist_brief}`. Conversation history preserves `response_agent` per assistant message. | — |

## 3. Domain Model

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 3.1 | Required user preferences | ⚠️ | Core slots (`city_or_area`, `visit_window`, `dayparts`, `interests`, `budget`) are collected and gate handoff. `anchor_location` is optional; `age`, `accessibility_tags`, `family_friendly`, `indoor_outdoor_preference` are present on the model but no intake prompt actively pushes for them. | Intake prompts for optional filter fields; visit_window normalization to ISO date-range. |
| 3.2 | Handoff state fields | ✅ | All required fields present plus `retrieval_plan`, `retrieval_jobs`, `sources_hit`, `ingest_batch_id`, `proposal_summary`, `validation_error`. | — |

## 4. Agent Architecture

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 4.1 | Intake agent | ✅ | Extracts/confirms preferences, asks focused follow-ups, never recommends pre-handoff, emits handoff payload. Includes silent age-alcohol filter: a minor asking for pubs has those interests stripped and added to `hard_excludes` at extraction time. | — |
| 4.2 | Specialist agent | ✅ | Implemented via `ScoutGraph` per-worker subgraph (`build_query → search → fetch → qualify → aggregate`), fan-in applies hard SPARQL gates, ranks, returns proposals grounded in `:derivedFrom` provenance. | — |
| 4.3 | Specialist-owned scout workers | ✅ | `event_scout`, `venue_scout`, `editorial_scout` (DDG), `anthropic_web_scout` (Claude `web_search`), `gemini_web_scout` (Google grounding). Each declares category, source_sites, search_backend, max_results. | `maps_or_geo_scout` as a named worker (geo lookup currently runs inline in `SpecialistService.prepare`). |

## 5. Configuration-Driven Definition

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 5 | Config-driven agents, workers, prompts, constraints, slots, tool bindings, routing, ranking | ✅ | `config/agents_config.yaml` is the single source. Runtime overrides via `PUT /settings` compose on top at adapter build time. | Per-worker prompts (scouts currently share the specialist's qualifier prompt); externalized ranking policy. |

## 6. Internet RAG and Tooling

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 6.1 | Real internet retrieval | ✅ | DDG scrape via `ddgs`, page fetch via `PageFetcher`, plus native-provider search through Anthropic `web_search` and Gemini Google Search grounding. | — |
| 6.2 | Explicit tool pre/post contract | ✅ | `GeoLookupTool.preprocess → fetch → postprocess` against Nominatim with graceful fallback (`GeoLookupResult.fallback_used=True`). Covered by `tests/test_tool_contract.py`. | — |
| 6.3 | Source preservation | ✅ | `SourceDocument` persisted with `:contentHash`, `:httpStatus`, `:rawText`, `:sourceSite`, `:sourceUrl`, `:fetchedAt`, `:queryUsed`, `:extractorName`, `:ingestBatchId` indexed as triples. `Activity` → `:derivedFrom` → `SourceDocument`. Cross-batch dedup by `content_hash` is applied on the save path: a pre-existing hash short-circuits persistence and surfaces `nocturne:deduplicated: true` in the PROV-O log. | — |

## 7. Graph Requirements

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 7.1 | Two-layer graph model | ✅ | `SourceDocument` for raw evidence, `Activity` for normalized candidates, linked by `:derivedFrom`. | — |
| 7.2 | Minimum Activity fields | ⚠️ | Indexed triples: `city`, `area`, `category`, `date` (HARD REQUIREMENT), `ageMin`, `alcoholServed`, `familyFriendly`, `dayparts`, `interestTags`, `accessibilityTags`, cost fields. `start_time` / `end_time` / `indoor_outdoor` / `lat` / `lon` are indexed only when populated by the qualifier. | Always-index geo/time triples regardless of qualifier output. |
| 7.3 | Minimum SourceDocument fields | ✅ | All fields indexed as triples (see §6.3). | — |
| 7.4 | Hard gates before ranking | ✅ | Date is a REQUIRED gate (activities without a date drop out). City, age, budget, family-friendly, accessibility are all hard SPARQL filters. `hard_excludes` applied structurally as `FILTER NOT EXISTS` over `:category` / `:interestTag` / `:accessibilityTag`. Alcohol is clamped to `age_min >= 21` at qualification time. | — |

## 8. Token Usage Tracking

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 8 | Per-agent, per-conversation, persisted, queryable | ✅ | Persisted as `:hasUsage` triples; exposed at `GET /conversations/{id}/usage` with per-agent totals. | Real tokenizer (`tiktoken`) for OpenAI fallback; cached-input tokens as a separate column. |
| 8 | Real provider token counts | ⚠️ | Captured from `response_metadata` when providers expose it (`usage.input_tokens`/`output_tokens` for Anthropic, `usage_metadata` for Google, `usage` for OpenAI). Word-count fallback otherwise. | Tokenizer-based fallback; Anthropic thinking-token split. |

## 9. API Contract

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 9 | Required endpoints | ✅ | `POST /conversations`, `POST /conversations/{id}/messages`, `GET /conversations/{id}`, `GET /conversations/{id}/usage` all at root. Plus `GET`/`POST /conversations/{id}/export.jsonld` and `GET`/`PUT`/`DELETE /settings`. | — |
| 9 | `GET /conversations/{id}` shape | ✅ | Returns history, per-assistant-message agent attribution, current state including handoff + retrieval trace. | — |

## 10. Testing Requirements

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 10 | 3–5 meaningful tests | ✅ | 33 total (30 run offline, 3 `live_llm`-gated): unit coverage for tool pre/post contract, page fetcher, scout aggregate, orchestrator cache, specialist pipeline; E2E for intake handoff trigger, mocked-LLM orchestration, tool failure path, age-gate, export/import, settings override, usage attribution, provenance grounding, hard-excludes, date-required gate. Deterministic, no live API keys required for the default run. | — |

## 11. Design Document Coverage

| § | Requirement | Status | Notes | Deferred |
|---|---|---|---|---|
| 11 | DESIGN.md covers §§A–D | ✅ | Paragraph-form treatment of streaming, quality scoring, scaling, cost, each with tradeoffs and a "Considered and deferred" mini-list. | — |

## 12. Non-Goals

Out of scope for this code test: frontend experience, full production scraper coverage, perfect recommendation quality, full observability/billing implementation. Priority is a clean, explainable architecture demonstrating the handoff, specialist-owned fan-out, graph-backed filtering, and inspectable usage tracking.

## Deferred — global list

- Real tokenizer for OpenAI fallback (`tiktoken`); Anthropic tokenizer for Claude fallback.
- Intake normalization of `visit_window` to an ISO date range.
- Supervisor-LLM routing at the orchestrator level (needed once we cross ~5 public agents).
- Prometheus cost export (`/metrics`) for Grafana dashboards.
- Intake prompts for optional filter fields (`age`, `accessibility_tags`, `family_friendly`, `indoor_outdoor_preference`).
- Always-index geo/time triples on `Activity` regardless of qualifier output.
- Per-worker prompts; externalized ranking policy in config.
