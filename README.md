# Nocturne

Nocturne is a personal-use city-visit planner — a travel companion for weekend trips and work-travel stopovers. A two-agent conversational planner where `concierge_intake` normalizes a visit ask into structured preferences, then `proposal_specialist` fans out scout workers, qualifies evidence through an Oxigraph RDF store behind SPARQL hard gates, and returns ranked proposals with full provenance.

All state and provenance live in Oxigraph. Every request emits a PROV-O ND-JSON audit log. Provider and model are hot-swappable per-agent via `PUT /settings`.

## Prerequisites

- Docker Desktop
- One of: `ANTHROPIC_API_KEY` (default), `OPENAI_API_KEY`, or `GOOGLE_API_KEY`.

## Quickstart

```
cp .env.example .env          # then edit to add your key
docker compose up --build
open http://localhost:8000/docs   # Scalar API explorer
```

## Environment variables

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Enables Anthropic provider + `web_search` scout. Default provider. |
| `GOOGLE_API_KEY` | Enables Gemini provider + grounded-search scout. |
| `OPENAI_API_KEY` | Enables OpenAI provider. |
| `DEFAULT_PROVIDER` | `anthropic` \| `openai` \| `google`. Applied at cold start. |
| `MODEL_NAME` | Default model id for the default provider. |
| `OXIGRAPH_PATH` | On-disk RDF store directory. Defaults to `/app/oxigraph-data`. |
| `LOGS_DIR` | PROV-O ND-JSON audit log directory. Defaults to `logs/`. |

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/conversations` | Create a conversation; returns `{id}`. |
| `POST` | `/conversations/{id}/messages` | Send a user turn; runs the DAG. |
| `GET` | `/conversations/{id}` | Full history + state + per-message agent attribution. |
| `GET` | `/conversations/{id}/usage` | Per-agent token totals. |
| `GET` | `/conversations/{id}/cost` | Per-agent + total USD cost against the model pricing registry. |
| `GET` | `/conversations/{id}/export.jsonld` | Export conversation as JSON-LD. |
| `POST` | `/conversations/{id}/export.jsonld` | Re-import a previously exported conversation. |
| `GET` / `PUT` / `DELETE` | `/settings` | Read, hot-swap, or reset runtime provider/model overrides. |

## Live provider swap

```
curl -X PUT http://localhost:8000/settings -H 'content-type: application/json' -d '{
  "agents": {
    "concierge_intake":    {"provider":"anthropic","model":"claude-haiku-4-5"},
    "proposal_specialist": {"provider":"gemini","model":"gemini-2.5-flash-lite"}
  },
  "google_api_key": "..."
}'
```

The next turn uses the new adapters. No restart.

## Cost per conversation

`GET /conversations/{id}/cost` applies the model pricing registry to captured input/output token totals and returns per-agent + total USD.

| Model                 | Input $/1M | Output $/1M | ~Cost/turn |
|---|---|---|---|
| claude-haiku-4-5      | $1.00      | $5.00       | $0.0003    |
| claude-sonnet-4-6     | $3.00      | $15.00      | $0.0009    |
| gemini-2.5-flash-lite | $0.025     | $0.10       | $0.00001   |
| gemini-2.5-flash      | $0.075     | $0.30       | $0.00003   |
| openai gpt-4o-mini    | $0.15      | $0.60       | $0.00005   |

Per-turn estimates assume ~250 input tokens + ~50 output tokens. A full two-turn conversation (intake + specialist with five scouts, each qualifying 1–3 sources) lands in the $0.002–$0.005 range on the Anthropic default.

Reproduce with `python scripts/benchmark_providers.py` — prints intake+qualifier wall time and token counts per provider.

## Observability (PROV-O audit log)

Every request emits one ND-JSON line per graph-node execution to `logs/<conversation_id>/<request_id>.ndjson`. Each line is a self-contained `prov:Activity` — the DAG is the log.

```json
{"@id":"urn:nocturne:activity:787fd13f-...","@type":"prov:Activity","prov:activityType":"intake.apply_user_message","prov:wasAssociatedWith":{"@id":"urn:nocturne:agent:concierge_intake","nocturne:role":"concierge_intake"},"prov:startedAtTime":"2026-04-24T03:01:19.520292+00:00","prov:endedAtTime":"2026-04-24T03:01:19.521093+00:00","prov:used":[{"@id":"urn:nocturne:entity:user_message:92d8dfce...","nocturne:kind":"user_message","nocturne:contentHash":"92d8dfce..."}],"prov:generated":[{"@id":"urn:nocturne:entity:assistant_response:12f3fc7b...","nocturne:kind":"assistant_response"}],"nocturne:conversationId":"90dbb3f8-...","nocturne:requestId":"6c3d38e5-...","nocturne:durationMs":0}
```

Fields present on every activity:

- `@id` — URN of the `prov:Activity` record.
- `prov:activityType` — node label (`intake.apply_user_message`, `scout.qualify`, `specialist.finalize`, `conversation.turn`).
- `prov:wasAssociatedWith.nocturne:role` — owning agent (`concierge_intake`, `proposal_specialist`, a scout name).
- `prov:startedAtTime` / `prov:endedAtTime` — ISO-8601 with timezone.
- `prov:used[]` — input entities with `nocturne:contentHash`.
- `prov:generated[]` — output entities.
- `prov:wasInformedBy` — parent activity URN (ties a scout step back to `specialist_plan`).
- `nocturne:conversationId` / `nocturne:requestId` — correlation keys (propagated from `X-Request-Id`).
- `nocturne:durationMs` — integer milliseconds for the node.

Tests assert against this log rather than LLM text — `tests/e2e/test_api_e2e.py::test_request_id_header_propagates_and_correlates_log` is the canonical example.

## JSON-LD conversation export

`GET /conversations/{id}/export.jsonld` returns a complete, self-describing export — history, current `TripState`, requirement entities, qualified activities, source documents, and per-agent token usage. `POST` of the same shape re-imports it (round-trippable, covered by a test).

```json
{
  "@context": {"nocturne": "http://ontology.city-explorer.org/nocturne#"},
  "@type": "nocturne:ConversationExport",
  "conversationId": "90dbb3f8-...",
  "exportedAt": "2026-04-24T03:05:00+00:00",
  "history": [
    {"role": "user", "content": "I'm visiting SoHo this weekend..."},
    {"role": "assistant", "agent": "concierge_intake", "content": "..."}
  ],
  "state": {
    "preferences": {"city_or_area": "SoHo", "dayparts": ["evening"], "budget": {"min_amount": 25, "max_amount": 75, "currency": "USD"}, "is_complete": true},
    "handoff": {"ready": true, "triggered_by": "concierge_intake"},
    "proposal_summary": {"activities": [...]}
  },
  "activities": [{"canonical_title": "Evening Food & Art Crawl", "source_document_ids": ["s1"], ...}],
  "source_documents": [{"id": "s1", "source_url": "https://timeout.com/...", "raw_text": "...", "content_hash": "..."}],
  "usage": [{"agent": "concierge_intake", "model": "claude-haiku-4-5", "input_tokens": 412, "output_tokens": 137}]
}
```

Top-level shape: `@context`, `@type`, `conversationId`, `exportedAt`, `history`, `state`, `requirements`, `activities`, `source_documents`, `usage`.

## Tests

```
docker compose run --rm nocturne pytest tests/
```

## Known gaps (intentional for this demo)

1. `/settings` is unauthenticated. Anyone who can reach the port can inject API keys and switch models.
2. PROV-O logs in `logs/` grow unbounded. No rotation or compaction — rotate externally if running longer than a few hours.
3. Gemini grounding URLs are stored as `vertexaisearch.cloud.google.com/grounding-api-redirect/...` redirector URLs, not final publisher URLs. Resolving them takes an extra HTTP hop we do not make.
4. No client-side pooling for provider SDKs. Each LLM call builds a fresh `ChatAnthropic` / `ChatGoogleGenerativeAI` / `ChatOpenAI`.
5. No DDG retry backoff beyond "retry returns empty". If DuckDuckGo rate-limits us, the scout records an empty `RetrievalJob`.
6. JSON-LD import does no deep schema validation. `POST /conversations/{id}/export.jsonld` accepts anything matching the Pydantic surface.
7. Source-document `raw_text` is included verbatim in exports. PII risk if scraped pages had sensitive content.
8. Model-price drift. The cost endpoint applies *current* pricing to all historical tokens — no price snapshot is captured at turn time.
9. Cache-read input tokens aren't separated from regular input tokens. Anthropic + Gemini bill cached prompt prefix at ~10% of normal rate; we count it at 100%, so `/cost` over-reports when prompt caching actually hits. `app/domain/model_pricing.py` would need a `cached_input_per_million` column.
10. Reasoning / thinking tokens are lumped into the output column. Claude-thinking and Gemini-2.5-pro emit a separate "thoughts" token count; we neither read it nor price it separately. This under-reports spend on reasoning-heavy runs. Addressed by exposing `output_token_details.reasoning` as a third `AgentCost` column.
11. Token decoding logs a drift warning (`token_usage.normalize_usage: no recognised metadata envelope`) if the provider SDK ships a new envelope shape we don't know about. Operators should treat that warning as a cost-accuracy incident.

## Design

See [DESIGN.md](./DESIGN.md) for the PDF-topic write-up (streaming, quality scoring, scaling, cost) and [ARCHITECTURE_PLAN.md](./ARCHITECTURE_PLAN.md) for a current-architecture sketch. Per-section status lives in [SPEC.md](./SPEC.md). Release notes in [CHANGELOG.md](./CHANGELOG.md).

## Repository layout

- `app/api/` — FastAPI routers: conversations + settings.
- `app/services/` — `IntakeService`, `SpecialistService`, `NocturneOrchestrator` (LangGraph build), `ScoutGraph` (per-worker subgraph).
- `app/tools/` — `WebSearchTool` (DDG / Anthropic / Gemini backends), `GeoLookupTool` (Nominatim), `PageFetcher`.
- `app/domain/` — Strict Pydantic V2 models.
- `app/observability/` — PROV-O ND-JSON activity log, request-id context var.
- `app/database/` — Oxigraph-backed `GraphStore` + conversation/activity/source persistence.
- `app/core/` — Settings, LLM adapter factory, runtime overrides store.
- `config/` — `agents_config.yaml`, `city-events.ttl` seed.
- `scripts/` — `benchmark_providers.py`, `build_code_map.py`.
- `tests/` — Unit + E2E.
