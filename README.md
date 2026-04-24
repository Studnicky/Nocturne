# Nocturne

Nocturne is a personal-use city-visit planner, a travel companion for weekend trips and work-travel stopovers. A two-agent conversational planner where `concierge_intake` normalizes a visit ask into structured preferences, then `proposal_specialist` fans out scout workers, qualifies evidence through an Oxigraph RDF store behind SPARQL hard gates, and returns ranked proposals with full provenance.

All state and provenance live in Oxigraph. Every request emits a PROV-O ND-JSON audit log. Provider and model are hot-swappable per-agent via `PUT /settings`.

## Prerequisites

- Docker Desktop (or Docker Engine + compose v2).
- At least one provider API key: `ANTHROPIC_API_KEY` (default, benchmarked cheapest for this workload), `GOOGLE_API_KEY`, or `OPENAI_API_KEY`.

## Quickstart

```bash
# 1. Clone and enter the repo
cd nocturne

# 2. Populate your provider key(s)
cp .env.example .env
$EDITOR .env                       # set ANTHROPIC_API_KEY=sk-ant-...
                                   # (or GOOGLE_API_KEY / OPENAI_API_KEY;
                                   # leave unused ones blank)

# 3. Bring up the stack
docker compose up --build          # first boot: ~60s image build

# 4. Confirm it's live
curl -sSf http://localhost:8000/openapi.json | jq '.info'

# 5. Open the API explorer
open http://localhost:8000/docs    # Scalar, interactive endpoint tester
```

If you skip step 2, startup logs a warning and every turn will short-circuit with `"The LLM provider rejected the API key"`. The server still runs so you can hit the non-LLM endpoints (`/openapi.json`, `/docs`, `/settings`).

## Configuration

Two layers, applied in priority order (last wins):

1. **`.env`**: static defaults baked into the container at cold boot. Good for the key, `DEFAULT_PROVIDER`, and `MODEL_NAME`. Edit `.env` then `docker compose up --force-recreate`.
2. **`PUT /settings`**: hot-swappable, per-agent overrides. No restart. Survives until container restart or `DELETE /settings`. Good for A/B comparing providers on a live conversation.

Inspect effective configuration any time with `curl -sS http://localhost:8000/settings | jq`.

`config/agents_config.yaml` pins per-agent prompts, constraints, and scout workers. The agents section is read at orchestrator build, `PUT /settings` overrides provider/model at that layer; to change prompts or scout config you edit the yaml and restart.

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

Reproduce with `python scripts/benchmark_providers.py`, prints intake+qualifier wall time and token counts per provider.

## Observability (PROV-O audit log)

Every request emits one ND-JSON line per graph-node execution to `logs/<conversation_id>/<request_id>.ndjson`. Each line is a self-contained `prov:Activity`, the DAG is the log.

```json
{"@id":"urn:nocturne:activity:787fd13f-...","@type":"prov:Activity","prov:activityType":"intake.apply_user_message","prov:wasAssociatedWith":{"@id":"urn:nocturne:agent:concierge_intake","nocturne:role":"concierge_intake"},"prov:startedAtTime":"2026-04-24T03:01:19.520292+00:00","prov:endedAtTime":"2026-04-24T03:01:19.521093+00:00","prov:used":[{"@id":"urn:nocturne:entity:user_message:92d8dfce...","nocturne:kind":"user_message","nocturne:contentHash":"92d8dfce..."}],"prov:generated":[{"@id":"urn:nocturne:entity:assistant_response:12f3fc7b...","nocturne:kind":"assistant_response"}],"nocturne:conversationId":"90dbb3f8-...","nocturne:requestId":"6c3d38e5-...","nocturne:durationMs":0}
```

Fields present on every activity:

- `@id`, URN of the `prov:Activity` record.
- `prov:activityType`, node label (`intake.apply_user_message`, `scout.qualify`, `specialist.finalize`, `conversation.turn`).
- `prov:wasAssociatedWith.nocturne:role`, owning agent (`concierge_intake`, `proposal_specialist`, a scout name).
- `prov:startedAtTime` / `prov:endedAtTime`, ISO-8601 with timezone.
- `prov:used[]`, input entities with `nocturne:contentHash`.
- `prov:generated[]`, output entities.
- `prov:wasInformedBy`, parent activity URN (ties a scout step back to `specialist_plan`).
- `nocturne:conversationId` / `nocturne:requestId`, correlation keys (propagated from `X-Request-Id`).
- `nocturne:durationMs`, integer milliseconds for the node.

Tests assert against this log rather than LLM text, `tests/e2e/test_api_e2e.py::test_request_id_header_propagates_and_correlates_log` is the canonical example.

## JSON-LD conversation export

`GET /conversations/{id}/export.jsonld` returns a complete, self-describing export, history, current `TripState`, requirement entities, qualified activities, source documents, and per-agent token usage. `POST` of the same shape re-imports it (round-trippable, covered by a test).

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

Two cohorts gated by the `live_llm` pytest marker.

```bash
# Default, 42 hermetic tests, no network, no API spend. ~50s.
docker compose run --rm nocturne pytest tests/

# Live cohort, 3 tests hitting real Anthropic / Gemini. Needs a valid key
# in the container env. ~4 minutes.
docker compose run --rm -e ANTHROPIC_API_KEY=$ANTHROPIC_API_KEY \
  nocturne pytest tests/ -m live_llm

# Single test file, verbose, with print output
docker compose run --rm nocturne pytest tests/test_token_usage.py -v -s

# Run outside docker (host python + .venv)
source .venv/bin/activate
python -m pytest tests/ -m "not live_llm"          # default
python -m pytest tests/ -m live_llm                # live cohort
python -m pytest tests/                            # everything (respects addopts default-skip)
```

The non-live cohort stubs LLM calls via `tests/fixtures/stub_chat_model.StubChatModel`, prime a structured response, feed it through the real `RequirementExtractor` / `ActivityQualifier`, assert the full graph.

## Conversation flow

The user does **not** dump the full ask in one message. `concierge_intake` asks targeted follow-up questions one slot at a time until all required preferences are populated, then triggers handoff. Mid-conversation refinements are first-class, the user can change interests, budget, or party mid-plan and the specialist re-dispatches.

1. **Progressive intake.** Each user turn runs through `RequirementExtractor`, which produces a `VisitPreferences` delta and a `missing_slots` list. If anything required is still missing, intake returns a question aimed at the first missing slot. Required slots today: `city_or_area`, `visit_window`, `dayparts`, `interests`, `budget`, `age`, `party_type`.
2. **Silent gates during intake.** If the user says they're 17 and lists alcohol-related interests, those interests are stripped and moved to `preferences.hard_excludes` so downstream SPARQL never returns pubs. Nothing is hard-rejected, the planner just quietly filters.
3. **Handoff.** As soon as `missing_slots == []`, `HandoffState.ready` flips True and `route_after_intake` routes the **same turn** to `specialist_plan → scouts → proposal_specialist`. The user's slot-completion message and the proposal come back in one round trip, no "hand off is ready" intermediate reply.
4. **Refinement.** After handoff, any subsequent user message re-enters `concierge_intake`. New preferences merge into the existing `VisitPreferences`. If the merge produces changes (new excludes, different budget, different interests), `specialist_plan` re-runs with a fresh `ingest_batch_id` and the specialist produces an updated proposal set. Cross-batch dedup prevents the same `SourceDocument` being re-ingested.
5. **Context preserved across the whole flow.** Every turn sees the full `TripState`, the running `RequirementEntity` list (with `requires` / `prefers` / `excludes` relations), and the PROV-O audit chain.

## Sample end-to-end interaction

A real progressive-intake conversation + mid-conversation refinement + settings hot-swap + cost inspection + JSON-LD export. Copy-paste into a shell with the stack running. Expected output patterns noted inline.

```bash
#!/usr/bin/env bash
set -e
BASE=http://localhost:8000
say() { printf "\n\033[1;34m==> %s\033[0m\n" "$*"; }

# -- 1. Start a conversation -------------------------------------------------
CONV=$(curl -sS -X POST $BASE/conversations | jq -r .id)
say "conversation: $CONV"

# Helper, send one user turn and pretty-print agent + content.
turn() {
  curl -sS -X POST $BASE/conversations/$CONV/messages \
    -H 'content-type: application/json' \
    -d "{\"content\":$(jq -Rn --arg c "$1" '$c')}" \
    | jq -r '"[\(.agent)] \(.content)"'
}

# -- 2. Vague opener, user says almost nothing -----------------------------
#       Intake fills city_or_area + visit_window, asks for the first missing
#       required slot (dayparts).
say "turn 1, vague opener"
turn "I'm visiting SoHo this weekend."
#   expected: [concierge_intake] What times of day do you want ideas for?

# -- 3. User supplies dayparts ----------------------------------------------
say "turn 2, dayparts"
turn "Evenings, mostly."
#   expected: [concierge_intake] What kinds of things do you want to do?

# -- 4. User supplies interests ---------------------------------------------
say "turn 3, interests"
turn "Art galleries and good food."
#   expected: [concierge_intake] What budget range should I target per person...?

# -- 5. User supplies budget -------------------------------------------------
say "turn 4, budget"
turn "Let's say \$25 to \$75 per person."
#   expected: [concierge_intake] What is the traveller's age?

# -- 6. User supplies age ----------------------------------------------------
say "turn 5, age"
turn "I'm 32."
#   expected: [concierge_intake] Who are you travelling with? (solo, couple, family...)

# -- 7. User supplies party type, completes intake AND runs specialist -----
#       All required slots are populated now. missing_slots == []. Handoff
#       flips ready=True. The LangGraph `route_after_intake` conditional edge
#       fires in the SAME turn: specialist_plan dispatches five scouts
#       (eventbrite.com, tripadvisor.com, timeout.com via DDG + Anthropic
#       web_search + Gemini grounded search); qualifier normalizes hits into
#       Activities; SPARQL applies hard gates (date-range, age, budget,
#       alcohol); specialist ranks and returns the proposal. One round-trip,
#       no "confirm handoff first" intermediate reply.
say "turn 6, completes intake → specialist runs in same turn"
turn "My partner."
#   expected: [proposal_specialist] "Here are three evening options in SoHo..."

# -- 8. Mid-conversation refinement -----------------------------------------
#       User changes a constraint after seeing results. Intake re-runs (it
#       ALWAYS runs first in the graph), merges the new preference in (or
#       records it as an EXCLUDES requirement), then the specialist
#       re-dispatches against the updated gate with a fresh ingest_batch_id.
say "turn 7, refinement: cheaper"
turn "Those look great but can you keep everything under \$50 per person?"
#   expected: [proposal_specialist] updated list with cheaper alternatives.

say "turn 8, refinement: swap a category"
turn "Actually drop the galleries, I want live music instead."
#   expected: [proposal_specialist] updated list reflecting music, not art.

# -- 10. Inspect conversation state + per-message agent attribution --------
say "history"
curl -sS $BASE/conversations/$CONV | jq '.history[] | {role, agent, content: (.content[0:100])}'

# -- 11. Token usage per agent ----------------------------------------------
say "usage"
curl -sS $BASE/conversations/$CONV/usage | jq

# -- 12. USD cost per agent (ModelPricingRegistry × captured tokens) --------
say "cost"
curl -sS $BASE/conversations/$CONV/cost | jq

# -- 13. Hot-swap the specialist to Gemini without restart ------------------
say "swap specialist → gemini"
curl -sS -X PUT $BASE/settings \
  -H 'content-type: application/json' \
  -d '{
        "agents": {
          "proposal_specialist": {"provider":"gemini","model":"gemini-2.5-flash-lite"}
        },
        "google_api_key": "'"$GOOGLE_API_KEY"'"
      }' | jq '.agent_overrides'

# -- 14. Next turn runs against the swapped provider ------------------------
say "turn 9, refinement on the swapped specialist"
turn "What's open late for dessert after the show?"
#   expected: [proposal_specialist] now answered by gemini-2.5-flash-lite.

# -- 15. Export the whole conversation as JSON-LD (round-trippable) --------
say "export"
curl -sS $BASE/conversations/$CONV/export.jsonld -o "nocturne-$CONV.jsonld"
jq '{type:"@type", messages:(.history|length), activities:(.activities|length), sources:(.source_documents|length), usage_agents:(.usage|length)}' "nocturne-$CONV.jsonld"

# -- 16. Tail the PROV-O audit log for the most recent request --------------
#        Every graph-node execution emits one ND-JSON line. prov:wasInformedBy
#        chains intake → specialist_plan → scout.search → scout.qualify →
#        specialist.finalize → conversation.turn.
say "PROV-O tail"
LATEST_LOG=$(ls -t logs/$CONV/*.ndjson | head -1)
jq -r '[
  ."prov:activityType",
  ."prov:wasAssociatedWith"."nocturne:role",
  ."nocturne:durationMs"
] | @tsv' "$LATEST_LOG"
```

**What to look for in the output:**

- Turns 1–5 come back with `[concierge_intake]` and a follow-up question targeting the next missing slot.
- Turn 6 fills the last required slot; `route_after_intake` sees `handoff.ready=True` and LangGraph continues straight into `specialist_plan` → scouts → `specialist.finalize` within the same request. Turn 6's reply is the **specialist's** proposal set, tagged `[proposal_specialist]`. There is no intermediate "handoff confirmation" message, the user gets the plan as soon as intake completes.
- Turns 7–8 are refinements, still `[proposal_specialist]`, but the content changes based on the new constraint. Each refinement gets a fresh `ingest_batch_id` (visible in PROV-O `specialist.plan` annotations). Cross-batch dedup keeps the same `SourceDocument` from being re-ingested by identical URLs.
- `usage` shows non-zero `input_tokens` / `output_tokens` per agent.
- `cost.agents[].total_cost_usd` is a small fraction of a dollar.
- After the swap in step 13, step 14's PROV-O log line shows `nocturne:durationMs` reflecting Gemini latency, not Anthropic's.

The `tests/test_progressive_intake_flow.py` scenario test mirrors this exact flow deterministically using `StubChatModel` / `StubSearchBackend` / `StubPageFetcher` fixtures, runs in under a second and asserts all of the above without spending API credit.

## Known gaps (intentional for this demo)

1. `/settings` is unauthenticated. Anyone who can reach the port can inject API keys and switch models.
2. PROV-O logs in `logs/` grow unbounded. No rotation or compaction, rotate externally if running longer than a few hours.
3. Gemini grounding URLs are stored as `vertexaisearch.cloud.google.com/grounding-api-redirect/...` redirector URLs, not final publisher URLs. Resolving them takes an extra HTTP hop we do not make.
4. No client-side pooling for provider SDKs. Each LLM call builds a fresh `ChatAnthropic` / `ChatGoogleGenerativeAI` / `ChatOpenAI`.
5. No DDG retry backoff beyond "retry returns empty". If DuckDuckGo rate-limits us, the scout records an empty `RetrievalJob`.
6. JSON-LD import does no deep schema validation. `POST /conversations/{id}/export.jsonld` accepts anything matching the Pydantic surface.
7. Source-document `raw_text` is included verbatim in exports. PII risk if scraped pages had sensitive content.
8. Model-price drift. The cost endpoint applies *current* pricing to all historical tokens, no price snapshot is captured at turn time.
9. Cache-read input tokens aren't separated from regular input tokens. Anthropic + Gemini bill cached prompt prefix at ~10% of normal rate; we count it at 100%, so `/cost` over-reports when prompt caching actually hits. `app/domain/model_pricing.py` would need a `cached_input_per_million` column.
10. Reasoning / thinking tokens are lumped into the output column. Claude-thinking and Gemini-2.5-pro emit a separate "thoughts" token count; we neither read it nor price it separately. This under-reports spend on reasoning-heavy runs. Addressed by exposing `output_token_details.reasoning` as a third `AgentCost` column.
11. Token decoding logs a drift warning (`token_usage.normalize_usage: no recognised metadata envelope`) if the provider SDK ships a new envelope shape we don't know about. Operators should treat that warning as a cost-accuracy incident.

## Design

See [DESIGN.md](./DESIGN.md) for the PDF-topic write-up (streaming, quality scoring, scaling, cost) and [ARCHITECTURE_PLAN.md](./ARCHITECTURE_PLAN.md) for a current-architecture sketch. Per-section status lives in [SPEC.md](./SPEC.md). Release notes in [CHANGELOG.md](./CHANGELOG.md).

## Repository layout

- `app/api/`, FastAPI routers: conversations + settings.
- `app/services/`, `IntakeService`, `SpecialistService`, `NocturneOrchestrator` (LangGraph build), `ScoutGraph` (per-worker subgraph).
- `app/tools/`, `WebSearchTool` (DDG / Anthropic / Gemini backends), `GeoLookupTool` (Nominatim), `PageFetcher`.
- `app/domain/`, Strict Pydantic V2 models.
- `app/observability/`, PROV-O ND-JSON activity log, request-id context var.
- `app/database/`, Oxigraph-backed `UnifiedStore` + `ConversationRepository`, `ActivityRepository`, `SourceDocumentRepository`, `RequirementRepository`.
- `app/core/`, Settings, LLM adapter factory, runtime overrides store.
- `config/`, `agents_config.yaml`, `city-events.ttl` seed.
- `scripts/`, `benchmark_providers.py`, `build_code_map.py`.
- `tests/`, Unit + E2E.

## Footnote

Not built from scratch for this code test. Started as city-exploration, a personal hobby project I've been working on since October 2025 in Next.js/TypeScript (same domain, same graph-based preference filtering, same semantic web underpinnings). For this walkthrough I rewrote the core in Python, swapped the custom orchestration for LangGraph, and assembled Nocturne as the demo. Patterns from synoma (my Node.js LLM router) and the cool ideas graveyard that is my backup hard drive carry through. The accompanying design docs in the GitHub Pages site are a peer-review product with AI (Gemini and Codex for exploration and tradeoffs, Claude for drafting and pushback), directed and shaped by me.
