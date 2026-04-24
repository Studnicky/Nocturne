# Nocturne

A two-agent conversational city-visit planner. A `concierge_intake` agent normalizes a user's visit ask into structured preferences; a `proposal_specialist` agent fans out scout workers, qualifies retrieved evidence through a Oxigraph RDF store behind SPARQL hard gates, and returns ranked proposals.

All state and provenance lives in Oxigraph. Every request emits a PROV-O ND-JSON audit log. Provider and model are hot-swappable per-agent at runtime via `PUT /settings`.

## Prerequisites

- Docker Desktop
- One of: `ANTHROPIC_API_KEY` (default) or `GOOGLE_API_KEY`. Ollama runs keyless inside the compose stack as a fallback.

## Quickstart

```
cp .env.example .env          # then edit to add your key
docker compose up --build
open http://localhost:8000/docs   # Scalar API explorer
```

First boot pulls the Ollama fallback models (`llama3.2:3b`, `mistral:latest`) — expect a few minutes on the first run. Subsequent starts are cached.

## Environment variables

| Variable | Purpose |
|---|---|
| `ANTHROPIC_API_KEY` | Optional. Enables Anthropic provider + `web_search` scout. |
| `GOOGLE_API_KEY` | Optional. Enables Gemini provider + grounded-search scout. |
| `OPENAI_API_KEY` | Optional. Enables OpenAI provider. |
| `OLLAMA_BASE_URL` | Defaults to `http://ollama:11434` inside compose. |
| `OXIGRAPH_PATH` | On-disk RDF store directory. Defaults to `/app/oxigraph-data` (bind-mounted). |
| `LOGS_DIR` | PROV-O ND-JSON audit log directory. Defaults to `logs/`. |

## API

| Method | Path | Purpose |
|---|---|---|
| `POST` | `/conversations` | Create a conversation; returns `{id}`. |
| `POST` | `/conversations/{id}/messages` | Send a user turn; runs the DAG. |
| `GET` | `/conversations/{id}` | Full history + state + per-message agent attribution. |
| `GET` | `/conversations/{id}/usage` | Per-agent token totals. |
| `GET` | `/conversations/{id}/export.jsonld` | Export conversation as JSON-LD. |
| `POST` | `/conversations/{id}/export.jsonld` | Re-import a previously exported conversation. |
| `GET` | `/settings` | Current effective settings + runtime overrides. |
| `PUT` | `/settings` | Hot-swap provider/model per agent and inject keys. |
| `DELETE` | `/settings` | Reset runtime overrides. |

## Live provider swap

```
curl -X PUT http://localhost:8000/settings \
  -H 'content-type: application/json' \
  -d '{
    "agents": {
      "concierge_intake":    {"provider":"ollama","model":"llama3.2:3b"},
      "proposal_specialist": {"provider":"anthropic","model":"claude-sonnet-4-6"}
    },
    "anthropic_api_key": "sk-ant-..."
  }'
```

The next turn uses the new adapters. No restart.

## Tests

```
docker compose run --rm nocturne pytest tests/
```

## Observability is the test harness

Agentic orchestration is hard to TDD against — failures are buried in non-deterministic LLM output and `Send` fan-out. We emit PROV-O ND-JSON per `prov:Activity` to `logs/<conversation_id>/<request_id>.ndjson` so tests can assert against the actual DAG the graph produced rather than the text it generated. Observability IS the test harness.

## Design

See [DESIGN.md](./DESIGN.md) for the PDF-topic write-up (streaming, quality scoring, scaling, cost) and [ARCHITECTURE_PLAN.md](./ARCHITECTURE_PLAN.md) for a current-architecture sketch.

## Repository layout

- `app/api/` — FastAPI routers: conversations + settings.
- `app/services/` — Agent services (`IntakeService`, `SpecialistService`), the `NocturneOrchestrator` LangGraph build, and the `ScoutGraph` per-worker subgraph.
- `app/tools/` — External-world tools: `WebSearchTool` (DDG / Anthropic / Gemini backends), `GeoLookupTool` (Nominatim), `PageFetcher`.
- `app/domain/` — Strict Pydantic V2 models: preferences, handoff, trip state, activity, source document, requirement entities, usage.
- `app/observability/` — PROV-O ND-JSON activity log, request-id context var.
- `app/database/` — Oxigraph-backed `GraphStore` + conversation/activity/source persistence.
- `app/core/` — Settings, LLM adapter factory, runtime overrides store.
- `config/` — `agents_config.yaml` (agents + workers + constraints), `city-events.ttl` seed.
- `scripts/` — `benchmark_providers.py` (intake+qualifier timing), `build_code_map.py`.
- `tests/` — Unit (tool contract, error classifier, page fetcher, scout aggregate) + E2E (`tests/e2e/test_api_e2e.py`).
