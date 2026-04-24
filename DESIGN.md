# Nocturne: Design Document

Answers to the PDF's four design questions (§§A-D). Each section has three direct Q&A pairs matching the PDF's sub-questions.

Web version of this same content lives at [studnicky.github.io/Nocturne](https://studnicky.github.io/Nocturne), with navigation and cross-references between the four sections.

---

## A. Streaming architecture

### Q1. How would you stream tokens from the LLM to the client (WebSocket, SSE, or other)?

SSE. It runs over plain HTTP, goes one way (server to client), reconnects automatically in the browser through `EventSource`, and matches the wire format most LLM providers already use on their streaming APIs. FastAPI has it out of the box with `sse-starlette`, which handles the framing, disconnect detection, and the periodic keepalive pings proxies need so they don't time out on long generations.

WebSocket isn't worth it here. We'd get bidirectional framing, custom reconnect logic, and sticky-session headaches for no real win, because the client has nothing to send mid-stream on a turn-based conversation. If push-to-talk cancel or mid-turn control ever becomes a feature, we add WebSocket for that specific channel. We don't replace SSE with it.

On the producer side, LangGraph already exposes `astream_events`, which emits typed events (`on_llm_new_token`, `on_chain_start`, `on_chain_end`, `on_tool_start`, `on_tool_end`) across every provider adapter. Those events go onto a bounded async queue, the SSE handler reads from the queue, framed events go to the client. The adapter pattern is the same one I already built in the pre-existing nodejs scaffold, synoma, which normalizes each provider's streaming envelope into a single `{content, delta, finishReason}` shape. LangGraph does the normalization here, SSE does the transport.

### Q2. How would you buffer tokens into sentence-level chunks for a downstream consumer (e.g., a TTS engine)?

Streaming is an output-side concern. Input is delimited by the user hitting Send, and that's it. The useful delimiters on the output side come from the producer:

- End of stream. LangGraph's `on_chain_end`, the same signal the scaffold surfaces as `finishReason: "stop"`. Always force-flush, whatever's in the buffer is the tail of what's being said.
- Agent handoff. `concierge_intake` finishes, `specialist_plan` starts. Clean break, flush what intake said, start a new chunk for the specialist.
- Tool boundary. A scout subgraph starts or finishes. Semantics change across the boundary, don't merge.

A consumer that flushes only on those three already produces decent chunks for most turns.

The harder case is inside a single agent's output, when one agent streams a multi-sentence paragraph and TTS needs it broken into prosodic units before the paragraph ends. A few strategies worth considering, roughly in order of sophistication:

**Fixed-size chunks.** Emit every N tokens or M characters. Simplest, cuts mid-word, unusable for TTS, fine only for a progress indicator.

**Debounce chunking.** LLM token arrival is bursty: short runs of tokens separated by natural pauses the model takes between thoughts. Emit whatever is buffered after X milliseconds of inter-token silence, with a hard ceiling (Y ms) so a never-pausing model doesn't hang the downstream. Two knobs, and it adapts to the model's own cadence without any linguistic work. Breaks on models that never pause.

**Regex on punctuation.** Flush on `.` `!` `?` newline, with a lookbehind for abbreviations. Cheap and synchronous, wrong on almost anything nontrivial ("Dr. Smith", "Washington, D.C.", URLs, numerals). Fallback only.

**NLP-aware sentence detection.** A real linguistic tokenizer that knows what a sentence is. pySBD (rule-based, fast, multi-language, designed for exactly this, easiest upgrade from regex). spaCy's Doc.sents (model-based, accurate but loads a 50-500MB language model and adds latency per call, overkill unless spaCy is already in the stack). NLTK PunktSentenceTokenizer (classical, trained on newspaper text, middle weight). syntok (Rust-backed, fast, good on streaming input).

The realistic production shape is a hybrid: a debounce timer and an NLP detector both watch the buffer, whichever fires first wins, a hard ceiling backstops both, stream-end forces a final flush.

Different downstreams want different chunk shapes, so two consumers read off the same token queue with different flush rules. One reads raw tokens for a progress UI, the other reads through the debounce+NLP layer for TTS or captions. They emit different SSE event types (`token`, `chunk`, `sentence`), the client subscribes to whichever it needs. If a slow consumer can't keep up, the slow queue drops oldest and emits a `gap` event so the client knows it missed content. Producer keeps running, audit log stays complete, only the presentation drops.

### Q3. How would you ensure chunks are delivered in strict order?

Every event carries an order number plus a small metadata tuple (producer id, parent event id, whatever else the consumer needs to reconstruct order). The order number goes on the SSE `id:` field, that's the wire-level sequence. The tuple sits in the event payload.

Single producer, single client. Server keeps a per-connection counter, increments on every event, writes it to `id:`. Inside one TCP connection this is redundant because TCP is already FIFO, but it matters on reconnect. `EventSource` automatically sends the last seen sequence back as a `Last-Event-ID` header, server replays from that sequence forward. A small server-side ring buffer of the last N events per connection supports the replay.

If the client was gone long enough that its last-seen sequence has aged out of the ring, server sends a `resync` event telling the client to re-fetch state via REST instead of continuing the stream. Explicit degradation beats silent data loss.

Multiple producers, single client (the fan-in case, scout subgraphs writing partial results into a merged stream). Each producer's private counter isn't enough, two producers at counter 5 can't agree on which came first. Fix is a shared ordering rule: every producer, when emitting, picks a counter one greater than both its own last value and the highest it's seen from any other producer. The tuple becomes `(global_seq, producer_id, local_seq)`. Global sequence is what the merger sorts on, producer id breaks ties, local sequence preserves each producer's own causality. The merger sorts by `global_seq` and writes a dense monotonic integer to the wire `id:`. Internal tuple never hits the wire.

That rule is the minimum needed for our case. Heavier schemes exist, where each producer tracks a list of counters one per peer so it can tell which events were concurrent vs causally related, but those only matter when the consumer needs to tell concurrent from causal, and for a browser streaming tokens that's overkill.

---

## B. Conversation quality scoring

### Q1. What criteria would you score on?

Four independent signals, each meaningful on its own, plus a rolled-up score on top. They catch different kinds of failure, so no single signal can look fine while the system is actually broken.

**Proposal-to-ask match.** Three ways to check it: re-run the filters (the specialist claimed hard filters, the evaluator re-runs those same filter queries, any activity that should've been filtered but wasn't is a bug); were the activities on-topic (subjective, a judge model reads the preferences and proposals and rates how well they line up); are the activities actually in the sources we cited (substring match on venue name first, judge-escalate paraphrase cases).

**Intake-to-handoff efficiency.** Turn count alone is bad, a rich ask legitimately takes more turns. Fix is to group sessions by how complex the ask was (simple, medium, rich) and compare actual turns against the typical count for that group. Also split the counter: turns before the handoff (should drop once saved preferences ship) and turns after the handoff (engagement, not waste).

**Cost per useful outcome.** Raw cost on its own pulls scoring the wrong way because cheap conversations are often the worst ones. The useful version is cost divided by results (dollars per activity that made it through the filters, quality score per dollar). Raw cost above a threshold matters only as an alert, not a score that drags the aggregate down.

**Direct feedback from the user.** Thumbs up/down, plus implicit signals (click through to maps, reservation link, copy the address, add to calendar, dwell time). Thumbs are noisy, treat each thumb as weak evidence that nudges the score by a small known amount, never spike. Always slice by session-completion, logged-in-or-anonymous, and which scout produced each proposal. Raw rates lie.

Two more that don't fit cleanly into the four but are too important to leave out:

**Did refinements actually work?** "Make it cheaper" means the next proposal set should have lower average price. "Drop galleries" means galleries shouldn't appear. Deterministic before-and-after math, no judge needed for most axes. Most reliable signal we can compute because it directly measures whether the system listened.

**Did the user come back?** Hardest signal to fake. D+7 and D+30 returns, second conversation at all, time between conversations, and the clincher: did things they liked in an earlier conversation show up as starting preferences in a later one (meaning the system actually remembered). Closest thing to real ground truth a recommendation product has.

Diversity and novelty are deliberately absent from the aggregate. They're not universally good. Some users want variety, others explicitly want their usual spots. We measure both but scale them by each user's inferred preference rather than treating "more variety" as always better.

### Q2. LLM-based, rule-based, or hybrid?

Hybrid. Each criterion goes to the kind of evaluator that actually fits it.

**Rule-based (counting and filtering).** Re-running the hard filters. Counting turns and normalizing by complexity group. Cost math. Checking refinement movement on the right axis. Tracking return rates. These are counters and arithmetic over data we already persist. An LLM would add noise and cost for no accuracy win.

**LLM-judged (actual judgment required).** Whether activities match the stated preferences. Whether paraphrased content in a source document actually supports a proposal's claim. These need judgment, not counting.

**Direct user signal.** Thumbs and engagement clicks. Not LLM, not rule, the user is the evaluator.

For the LLM-judged parts, the design choice that matters: three judges, each from a different model vendor (Anthropic, OpenAI, Google), scoring independently against the same rubric. Take the median so one weird judge can't skew the result. When the three disagree strongly, flag for human review, strong disagreement usually means a genuinely tough case.

Three known problems with single-judge evaluation, each with a fix: a Claude judge tends to favour Claude outputs (fix: cross-vendor panels); judges over-rate whichever item is first (fix: shuffle order per judge); judges over-rate longer responses (fix: cap target length in the rubric). Rule of thumb, never grade a model's output with the same model that produced it, self-grading just confirms whatever biases the generator already had.

### Q3. How would you handle scoring at scale without blocking the conversation flow?

Scoring never touches the request path. Four pieces do the work.

**Run it in the background.** Server kicks off a scoring job after sending the response. In the demo this is "start a task after sending the response". At scale, a real job queue (Redis + RQ, Celery, or similar) with its own worker pool.

**Sample, don't score everything.** 100% of flagged conversations (hard-filter failure, thumbs-down, cost outlier, explicit complaint). For the rest, maybe one in ten, stratified by scout backend, LLM vendor, first-time-vs-returning, and complexity group. Stratification catches regressions that only hit one slice.

**Share the lookup work.** Every evaluator reads from one shared context object built at the start of scoring that loads the conversation's state, proposals, sources, usage, and feedback once. Prevents paying retrieval costs multiple times or seeing inconsistent snapshots.

**One storage shape.** All evaluators write into the same `:QualityScore` node with conversation id, evaluator name, score, timestamp, optional pointer into the audit log. Adding a new evaluator is adding records, not migrating schemas.

Separately, a canary set of 30-50 fixed conversations with known-good proposals (stored as JSON-LD, reusing the existing import path) gets re-scored on every prompt or model change. This is the one synchronous piece and it runs in CI, not in the request path. Canary regression past a threshold fails the build. Everything else is after-the-fact, canary is the only piece that catches regressions before users see them.

---

## C. Scaling to many agents

### Q1. How would your configuration schema need to evolve?

"Many agents" means three genuinely different things, and the config evolves differently for each.

**Interpretation A: many workers fanning out from one specialist.** The demo pattern with more scouts. Additive only, more rows in `workers`, same shape. Cheapest expansion.

**Interpretation B: many specialists, each owning a deterministic task list.** The real question is "how many distinct tasks are we expanding to cover", not "how clever can the router be". LangGraph's DAG primitives already give us deterministic, gated fan-out, we don't need an LLM supervisor picking among specialists at runtime. Each agent entry gains a `role` (supervisor or worker) and an explicit `handles` list of task type identifiers. The DAG dispatches by lookup, not by prompt. No per-turn LLM decision to debug when routing misfires.

**Interpretation C: many separate products sharing a runtime.** Trip planner, recipe helper, tech support. Config gets a new top-level `products` layer above `agents`, each product carries its own complete agent and worker config. Tenants map to products at the gateway. Shared things (prompt registry, tool catalog, pricing) stay at root, per-product things nest below.

Shared field-level additions across all three interpretations:

- Capabilities as a list, not a single category. Priority field for tie-breaking.
- Schema version per agent entry. Unknown major version fails load. Unknown additive fields are ignored.
- Per-agent limits: cost ceiling per call, latency budget, max parallelism.
- Lifecycle flags: `enabled`, `shadow` (runs alongside, never reaches user), `canary_fraction` (traffic split).
- Fallback list, agents to try on failure.
- Dependencies: required env vars, required tools.
- Tenant scope: "all" or a list of allowed tenants.
- Ownership: which team owns the agent, where alerts route.

Bigger changes beyond adding fields:

**Prompts move to a registry.** System prompts become tracked artifacts, not YAML blocks. Config references a name and version. Rollback is a config change, not a code revert.

**Shared vs per-tenant config.** Global config (which agents exist) and per-tenant config (which agents tenant X can use, with what limits) become two files, merged at read time with tenant winning.

**Tools get their own section.** `search_backend: ddg` becomes a full tool entry with auth, rate limits, timeout, version. Tools are versioned artifacts like prompts.

**Validation and dry-run endpoint.** Strict load-time validation with per-field errors. `POST /settings/validate` lets an operator paste a proposed config and see errors without applying.

### Q2. How would you handle routing when multiple agents could plausibly handle a request?

Today's routing is hard-coded if-statements. Doesn't scale past three agents.

Real shape is two stages.

**Stage one, narrow down.** Three ways, pick one: static dispatch by capability label (cheapest, fails when capabilities overlap); description-similarity match (encode each agent's description as a vector, match request against all, take top few, no LLM call per request); supervisor LLM (reads state and agent list, picks one with rationale, expensive). In practice, similarity-match to three candidates, then supervisor picks among them or fans out.

**Stage two, pick among candidates.** Either fan out to all and rank results (free A/B), or pick based on past performance. Past-performance-only has a trap: new agents with no record never get tried, so they never build a record. A fraction of traffic always has to go to under-tested agents on purpose. Same logic e-commerce uses when it keeps showing untested products, it needs the data.

**Confidence bands.** "Plausibly" isn't binary. High confidence in one, just use it. Medium confidence across 2-3, fan out and rank. Low confidence, refuse and hand back to intake to ask a clarifying question. Better to re-ask than route wrong.

Two operational concerns: compound requests ("dinner and a show") decompose into plan steps, each routes independently through the same two-stage process, each node in the resulting DAG is its own evaluable unit. Handoff cycles (A routes to B routes back to A) are sometimes legitimate, but a per-conversation hop cap stops runaways.

### Q3. What breaks in the current design, and what would you change?

Three categories.

**What already scales fine:** the `Send[]` fan-out primitive, config-driven agents, JSON-LD export/import, readiness check, runtime override mechanism, pre/post-processor tool pattern.

**What gets swapped (same pattern, different implementation):** embedded Oxigraph to a managed graph database (GraphDB, Jena Fuseki, Stardog), SPARQL queries port as-is. File-per-request audit logs to a real pipeline (ELK, Loki, or object storage plus a search index). Single-slot cache to per-agent cache, keyed on provider/model/prompt version, Redis-backed. Process-memory runtime overrides to a shared store, tenant-scoped. In-process queue to a message broker (Kafka, Redis Streams, RabbitMQ). LangChain tool decorators to Model Context Protocol (MCP) for third-party interop. Single-process server to workers behind a load balancer.

**What doesn't exist yet:** the two-stage router from Q2. Performance-tracked selection with explicit exploration. Rate limiting per (tenant, agent) pair. Shadow mode for new agents. Canary rollout. Cross-vendor judge panel (see [§B](#b-conversation-quality-scoring)). Multi-tenant graph isolation. Agent lifecycle management (CRUD with audit trail). Hierarchical supervisors for large fleets. Per-agent observability (each agent gets its own error budget, cost ceiling, latency histogram, and on-call routing). Testing that scales (contract tests between agents, domain canary conversations, golden-output diffs on prompt changes). Ontology versioning via edge-routing: conversations get tagged with the schema version they were written under, gateway routes to a service instance running that version, blue/green deployment of versions alongside each other, new code never carries read-shims for old shapes.

**Infrastructure-level scaling decisions:** a set of platform calls has to land before real throughput is possible. Event bus with a mutex around shared mutable state (torus-flow topology: requests fan out, partial results fan back through a broker, consolidation on the way out). State in Redis or kv caches rather than Python process memory (runtime overrides, orchestrator cache, rate-limiter buckets, session lineage, all on a shared layer so any instance can serve any request). FIFO dispatch ordering per tenant and per conversation (each conversation gets its own partition key on the broker, strictly FIFO within, unbounded parallelism across). Provisioned concurrency for hot-path agents vs autoscaling with scale-to-zero for cold-path specialists (the config's SLO block from Q1 is where these targets live). Backpressure at the broker, not the web tier.

---

## D. Cost attribution and billing

### Q1. How would you handle different models at different price points per agent?

Most of this already works in the demo. Every agent declares its provider and model in the config. `PUT /settings` hot-swaps per agent without a restart. Pricing table (`app/domain/model_pricing.py`) is keyed on `(provider, model)`. `/cost` applies per-agent rates.

What changes for production:

**Prices move out of code into a table.** Pricing in a database table with `effective_from`/`effective_to` so historical costs can be recomputed from rates in effect at call time.

**More rate columns per model.** Today we track input-token and output-token prices. Not enough at real billing accuracy:

- Cached-input pricing. Anthropic and Google both offer roughly 90% off input tokens that are cache hits. Pricing normal rate over-bills heavy-cache workloads by 3-10x.
- Reasoning/thinking tokens. Claude extended thinking and Gemini reasoning both charge for internal reasoning tokens that aren't in visible output.
- Tool-use tokens. Tool definitions cost tokens, sometimes at the input rate, sometimes a different rate.

Each gets its own column on the pricing row and its own line on the per-call usage record so invoices itemize them.

**Tier-aware pricing.** Not every tenant pays the same rate. Enterprise contracts negotiate lower rates, volume customers hit discount tiers, BYOK customers pay the provider directly and we bill only a service fee. Table key extends from `(provider, model)` to `(provider, model, tier)`. Tier resolved per tenant from the contract record at pricing time.

### Q2. How would you calculate cost-per-conversation accurately?

The demo has the right data model and the wrong read path. The `/cost` endpoint's own docstring is honest: *"the active (provider, model) rate is applied to every prior token for that agent. Per-call routing history isn't persisted, so the numbers are demo-grade rather than exact billing truth."* That's the structural bug. If the model changes mid-conversation or prices shift, today's `/cost` retroactively re-prices yesterday's call. The bill changes under the customer, which is unacceptable for real billing.

**Fix is to snapshot the rate at write time, not read time.** When a call happens, the pricing row that was in effect gets frozen onto the usage record alongside token counts (input rate, output rate, cached rate, reasoning rate, tool rate, provider, model, timestamp). `/cost` becomes a sum over stored rates. Current prices never touch historical cost.

Other things needed for billing accuracy:

**Persist provider and model per call, not just per agent.** If an agent's model changed mid-conversation, the historical record needs to know what actually served each call.

**Split token counts by type.** With Q1's rate columns, each usage record carries separate counts for input, cached input, output, reasoning, and tool tokens. Cost math multiplies each by its own rate.

**Idempotent usage events.** Each usage record gets a stable event ID. Retries use the same ID. Billing dedups on event ID before summing. Prevents a network blip from turning into a double-charge.

**Reconcile against provider invoices.** Monthly batch job pulls provider usage exports, joins against usage records, flags tenants whose computed cost drifts from our share of the provider's bill past a threshold.

**Multi-currency.** If any tenant pays in non-USD, currency and FX rate get snapshotted onto the usage record at write time.

None of this changes the `/cost` endpoint's external signature. Read path stays "sum over usage records". What changes is what those records carry.

### Q3. How would you expose usage data for client-facing billing dashboards?

Three surfaces, three audiences.

**REST rollup endpoints.** `/conversations/{id}/cost` is the leaf. The missing tiers: `/billing/users/{id}/usage`, `/billing/workspaces/{id}/usage`, `/billing/tenants/{id}/usage`, each with from/to and granularity parameters. All backed by the same SPARQL sum over stored usage records, just with different filter clauses.

**Export formats.** Usage endpoints accept `format=csv` for accounting imports and `format=jsonld` for audit (reuses the conversation export serialization).

**Materialized invoices.** Monthly batch rolls usage into a frozen invoice document per tenant at period close. Never recomputes. Source of truth for billing disputes.

**Usage event stream.** Every LLM call publishes a usage event onto a broker (Kafka, Redis Streams). Carries event ID, tenant, user, conversation, agent, provider, model, token counts by type, rate snapshot, computed cost, currency, timestamp, request id. Consumers subscribe for different reasons: a data warehouse (ClickHouse, BigQuery, Snowflake) for analytics and ad-hoc queries, an invoice-sync pipeline for Stripe-style usage-based billing, a websocket fan-out for live tenant dashboards. Event-sourced billing is what lets an invoicing dispute actually get resolved, "show me every call on 2026-04-24 between 14:00 and 15:00 UTC for tenant X" is a stream replay, not an aggregate reconciliation.

**Prometheus metrics.** Same counters exposed on `/metrics` (cost per agent, cost per model, cost per tenant, cache-hit rate, reasoning-token fraction). Grafana reads directly.

**Admin views.** Per-tenant margin (provider cost vs what tenant pays), outlier conversations, cache-hit rates per agent.

Tooling is boring and well-understood: Grafana + Prometheus, ClickHouse, the broker of choice. The interesting engineering is the Q2 write path that makes the data accurate in the first place.

---

## Footnote

Not built from scratch for this demo. Started as city-exploration, a personal hobby project I've been working on since October 2025 in Next.js/TypeScript (same domain, same graph-based preference filtering, same semantic web underpinnings). For this walkthrough I rewrote the core in Python, swapped the custom orchestration for LangGraph, and assembled Nocturne as the demo. Patterns from the pre-existing nodejs scaffold, synoma, and the cool ideas graveyard that is my backup hard drive carry through. These design answers are a peer-review product with AI (Gemini and Codex for exploration and tradeoffs, Claude for drafting and pushback), directed and shaped by me.
