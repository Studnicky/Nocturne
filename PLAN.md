# Submission Snapshot

One-page "built / skipped / deferred" snapshot. Architecture sketch in
[ARCHITECTURE_PLAN.md](./ARCHITECTURE_PLAN.md). Per-section status in
[SPEC.md](./SPEC.md). Release notes in [CHANGELOG.md](./CHANGELOG.md).

## Built

- Two public agents (`concierge_intake` + `proposal_specialist`) with explicit,
  inspectable handoff state.
- LangGraph DAG with conditional handoff and `Send`-based scout fan-out;
  per-worker `ScoutGraph` subgraph (`build_query → search → fetch → qualify → aggregate`).
- Five scouts across three retrieval strategies: DDG site-pinned (`event_scout`,
  `venue_scout`, `editorial_scout`), Anthropic `web_search` (`anthropic_web_scout`),
  Gemini grounded-search (`gemini_web_scout`).
- Oxigraph two-layer graph: `SourceDocument` with fully-indexed provenance
  triples and `Activity` with hard-gate triples (`:city`, `:date`, `:ageMin`,
  `:alcoholServed`, `:familyFriendly`, `:accessibilityTags`, `:interestTags`).
- Hard SPARQL gates applied before ranking. Date is REQUIRED. `hard_excludes`
  runs as `FILTER NOT EXISTS` structurally. Alcohol clamps `age_min ≥ 21` at
  qualification time.
- `GeoLookupTool` demonstrating the explicit pre/post contract against Nominatim,
  with graceful fallback covered by `tests/test_tool_contract.py`.
- PROV-O ND-JSON activity log per `request_id`. E2E tests assert against the
  actual DAG, not LLM text.
- Token usage captured from provider `response_metadata` (Anthropic, Google,
  OpenAI) with word-count fallback; exposed at `GET /conversations/{id}/usage`.
- `GET /conversations/{id}/cost` applying the model pricing registry.
- Hot-swappable `GET`/`PUT`/`DELETE /settings` — per-agent provider/model and
  key injection without restart.
- Conversation export/import via `GET`/`POST /conversations/{id}/export.jsonld`.
- Docker-only deliverable: `docker compose up --build`. No local-venv path.
- 13 tests (3 unit + 10 E2E), deterministic, no live API keys required.

## Skipped (intentional non-goals)

- Frontend. Scalar at `/docs` is the only UI.
- Production scraper coverage. DDG + two native-provider searches demonstrate
  source-appropriate retrieval; no per-site bespoke scrapers.
- Full billing stack (Prometheus export, per-turn price snapshots). DESIGN §D
  sketches the plan.
- Human-in-the-loop annotation pipelines. DESIGN §B sketches the plan.
- Supervisor-LLM routing. DESIGN §C sketches the plan.

## Deferred

See the "Deferred" column in [SPEC.md](./SPEC.md) for the authoritative list
and the "Known gaps" section in [README.md](./README.md) for runtime caveats.
Highlights: cross-batch `content_hash` dedup on the save path; `tiktoken`
tokenizer fallback; ISO date-range normalization for `visit_window`; intake
prompts for optional filter fields; always-index geo/time triples on `Activity`.
