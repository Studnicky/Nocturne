# Submission Snapshot

Living document, collapsed to a "built / skipped / deferred" snapshot now that the core slices have landed. See [ARCHITECTURE_PLAN.md](./ARCHITECTURE_PLAN.md) for the current-architecture description and [requirements.md](./requirements.md) for the per-section status table.

## We built

- Two public agents (`concierge_intake` + `proposal_specialist`) with explicit, inspectable handoff state.
- LangGraph DAG with conditional handoff and `Send`-based scout fan-out; per-worker `ScoutGraph` subgraph (`build_query → search → fetch → qualify → aggregate`).
- Five scouts across three retrieval strategies: DDG site-pinned (`event_scout`, `venue_scout`, `editorial_scout`), Anthropic `web_search` (`anthropic_web_scout`), Gemini grounded-search (`gemini_web_scout`).
- Oxigraph-backed two-layer graph: `SourceDocument` with fully-indexed provenance triples (`:contentHash`, `:httpStatus`, `:rawText`, etc.) and `Activity` with hard-gate triples (`:city`, `:date`, `:ageMin`, `:alcoholServed`, `:familyFriendly`, `:accessibilityTags`, `:interestTags`).
- Hard SPARQL gates applied before ranking. Date is REQUIRED. `hard_excludes` runs as `FILTER NOT EXISTS` structurally. Alcohol clamps `age_min ≥ 21` at qualification time.
- `GeoLookupTool` demonstrating the explicit PDF pre/post contract against Nominatim, with graceful fallback covered by `tests/test_tool_contract.py`.
- PROV-O ND-JSON activity log per `request_id`, written to `logs/<conversation_id>/<request_id>.ndjson`. E2E tests assert against the actual DAG, not LLM text.
- Token usage captured from provider `response_metadata` (Anthropic, Google, OpenAI) with word-count fallback; exposed at `GET /conversations/{id}/usage`.
- Hot-swappable settings via `GET`/`PUT`/`DELETE /settings` — per-agent provider/model and key injection without restart.
- Conversation export/import via `GET`/`POST /conversations/{id}/export.jsonld`.
- Docker-only deliverable: `docker compose up --build` boots Ollama, pre-pulls `llama3.2:3b` and `mistral:latest` via a one-shot init service, then starts Nocturne. No local-venv path in the README.
- 13 tests (3 unit + 10 E2E), deterministic, no live API keys required.

## We skipped (intentional non-goals)

- Frontend experience. Scalar at `/docs` is the only UI.
- Full production scraper coverage. DDG + two native-provider searches are enough to demonstrate source-appropriate retrieval; we did not build per-site bespoke scrapers.
- Full billing implementation (real ModelPricingRegistry + Prometheus export). DESIGN §D describes the plan.
- Human-in-the-loop annotation / SaaS eval pipelines. DESIGN §B describes the plan.
- Supervisor-LLM routing and the flat-to-registry config migration. DESIGN §C describes the plan.

## Deferred — visible to reviewers

See the "Deferred" column in [requirements.md](./requirements.md) for the authoritative per-section list. Highlights:

- Cross-batch dedup by `content_hash` (framework wired, not applied on save path).
- Real tokenizer (`tiktoken`) for OpenAI fallback; Anthropic tokenizer for Claude fallback.
- ISO date-range normalization for `visit_window`.
- Intake prompts for optional filter fields (`age`, `accessibility_tags`, `family_friendly`, `indoor_outdoor_preference`).
- Always-index geo/time triples on `Activity` regardless of qualifier output.

## Still to do before submission

- [ ] Final `docker compose up --build` cold-boot sanity check on a clean machine (verify Ollama init completes and first turn succeeds with Anthropic key present).
- [ ] Run the full test suite inside the container: `docker compose run --rm nocturne pytest tests/`.
- [ ] Spot-check `GET /conversations/{id}/usage` after a live turn with each provider (Anthropic default, Gemini override, Ollama override) to confirm usage attribution is non-zero.
- [ ] Tag the submission commit.
