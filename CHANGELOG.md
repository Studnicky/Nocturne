# Changelog

All notable changes to this project are documented here.

The format is based on [Keep a Changelog](https://keepachangelog.com/en/1.1.0/),
and this project adheres to [Semantic Versioning](https://semver.org/spec/v2.0.0.html).

## [0.1.0] - 2026-04-24

### Added

- Two-agent handoff: `concierge_intake` normalizes preferences into a
  `HandoffState`; `proposal_specialist` consumes the handoff and owns retrieval,
  qualification, and ranking.
- LangGraph DAG with conditional handoff routing and `Send`-based fan-out to
  scout workers; per-worker `ScoutGraph` subgraph
  (`build_query → search → fetch → qualify → aggregate`).
- Five scouts across three retrieval strategies: DDG site-pinned
  (`event_scout`, `venue_scout`, `editorial_scout`), Anthropic `web_search`
  (`anthropic_web_scout`), Gemini grounded-search (`gemini_web_scout`).
- Oxigraph-backed RDF store with two-layer graph model (`SourceDocument` +
  `Activity`) and SPARQL hard gates applied before ranking. Date is a REQUIRED
  gate; `hard_excludes` runs as structural `FILTER NOT EXISTS`; age, alcohol,
  family-friendly, and accessibility all enforced as hard SPARQL filters.
- PROV-O ND-JSON audit log — one line per graph-node execution, keyed by
  `request_id`, written to `logs/<conversation_id>/<request_id>.ndjson`. Tests
  assert against the log rather than LLM text.
- JSON-LD conversation export/import via `GET`/`POST /conversations/{id}/export.jsonld`.
  Round-trippable; covered by an E2E test.
- Runtime provider/model overrides via `GET`/`PUT`/`DELETE /settings` —
  per-agent swap and API-key injection with no restart. `PUT` and `DELETE`
  invalidate the compiled-graph cache so adapters rebind on the next turn.
- Cross-batch `SourceDocument` dedup on the save path — a pre-existing
  `content_hash` (scoped to the conversation) short-circuits persistence and
  surfaces `nocturne:deduplicated: true` in the PROV-O log.
- Orchestrator cache: the compiled LangGraph is built once per process and
  reused across requests; `/settings` mutations invalidate it.
- `GET /conversations/{id}/cost` endpoint applying a model pricing registry
  (Anthropic, Gemini, OpenAI) to captured token counts for per-agent and total
  USD cost.
- Provider adapters for Anthropic (`ChatAnthropic` + `web_search` tool), Google
  Gemini (`ChatGoogleGenerativeAI` + Google Search grounding), and OpenAI
  (`ChatOpenAI`).
- Docker-only deliverable: `docker compose up --build` starts the service
  against whichever provider key is in `.env`. No local-venv path.

### Changed

- None (first release).

### Deferred

- See the "Known gaps" section in [README.md](./README.md) and the per-section
  "Deferred" column in [SPEC.md](./SPEC.md).
