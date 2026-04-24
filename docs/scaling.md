---
layout: design
title: Scaling to many agents (§C)
heading: Scaling to many agents
description: "Design notes answering PDF §C: how the config schema evolves, how routing handles multiple plausible agents, and what breaks in the current design."
lede: Design notes answering PDF §C. Three questions, three answers.
active_page: scaling.html
permalink: /scaling.html
toc:
  - href: "#q1"
    label: "Q1. Config evolution"
  - href: "#q2"
    label: "Q2. Routing"
  - href: "#q3"
    label: "Q3. What breaks"
---

## Q1. How would your configuration schema need to evolve? {#q1}

"Many agents" can mean three genuinely different things, and the config evolves differently for each.

### Interpretation A: many workers fanning out from one specialist

The demo pattern with more scouts. Config evolution is purely additive, new rows in `workers`, same shape. This is the cheapest expansion, and most of what follows applies to it.

### Interpretation B: many specialists, each owning a deterministic task list

The real question here isn't "how clever can the router be", it's "how many distinct tasks are we expanding to cover?" We don't need an LLM supervisor picking among specialists at runtime, we have LangGraph's DAG primitives, fan-out is deterministic, gated, and testable. Each specialist declares a bounded list of task types it handles, the DAG dispatches by that list, the gating (hard filters, handoff readiness) stays on the graph edges where it's explicit and auditable.

Config-wise: each agent entry gains a `role` (supervisor or worker) and an explicit `handles` list of task type identifiers (not capability blurbs, actual enumerated task names). Supervisors gain a `manages` list naming the worker agents beneath them. A task arrives, a deterministic lookup finds the right worker, the DAG fans out with the same `Send[]` primitive already in the demo. No per-turn LLM decision to debug when routing misfires.

### Interpretation C: many separate products sharing a runtime

Trip planner, recipe helper, tech support, all different conversations with different state shapes and different agent fleets. Config gets a new top-level layer above `agents`, a product dimension, with each product carrying its own complete agent and worker config underneath. Tenants get mapped to products at the gateway, not in the agent config. Shared things (prompt registry, tool catalog, model pricing) stay at the root, per-product things nest below. In practice this is probably one config file per product, merged at load time.

### Shared field-level additions

All three interpretations share the same set of additions to each agent entry. Today's entries have a handful of fields (name, provider, model, system prompt, search backend, category). What they need at 10-20 agents:

- Capabilities as a list, not a single category. Two agents can both handle restaurants, the router needs to see the overlap. Add a priority field so there's a rule for breaking ties.
- A schema version on each agent entry. Loader refuses to start on an unknown major version. Additive changes are ignored if the loader doesn't recognize the field yet. Prevents silent drift as the config evolves.
- Per-agent limits. Cost ceiling per call, latency budget, maximum parallel invocations. Without these the router has no basis for cost-vs-quality tradeoffs.
- Lifecycle flags. `enabled` (can this agent take traffic at all), `shadow` mode (runs alongside the chosen agent for comparison, never reaches the user), `canary_fraction` (traffic split during rollout, say 5% of real requests).
- Fallback agents. Ordered list to try if this one fails. At scale reliability is a bigger problem than capability, declarative cascade is safer than a supervisor re-deciding in the middle of a turn.
- Dependencies. Which environment variables this agent needs, which tools. Existing readiness check extends naturally.
- Tenant scope. "Available to all" or a list of allowed tenants.
- Ownership. Which team owns the agent, where alerts go. At 20 agents the config becomes the source of truth for who gets paged when something breaks.

### A few bigger changes beyond adding fields

**Prompts move to a registry.** At 20 agents, system prompts are tracked artifacts, not YAML blocks pasted inline. Each prompt has a name and a version, the config just references the name. Rolling back a bad prompt becomes a config change, not a code revert.

**Shared vs per-tenant config.** Some of the config is global (which agents exist at all). Some is per-tenant (which agents can tenant X use, with which cost ceilings). Two files, merged at read time with tenant values winning where they overlap. Prevents a tenant tweak from requiring a global redeploy.

**Tools get their own section.** Today a worker just says `search_backend: ddg`. At scale each tool is its own entry, auth, rate limits per tenant, timeout budgets, version. Tools become versioned artifacts like prompts.

**Validation and a dry-run endpoint.** Config is strictly validated on load with per-field errors. A `POST /settings/validate` endpoint lets an operator paste a proposed config and see errors without applying anything. Prevents the 2am "typo broke startup" failure.

## Q2. How would you handle routing when multiple agents could plausibly handle a request? {#q2}

Today's routing is hand-coded if-statements between the two agents. That doesn't scale past three.

The real shape is two stages.

### Stage one, narrow down to a small set of candidates

With 20 agents, don't consider all of them for every request. Three ways:

- **Static dispatch by capability label.** Cheapest, look at what each agent advertises, match against the request's intent. Fine when capabilities are clean and don't overlap. Breaks as soon as two agents both claim "restaurant".
- **Description-similarity match.** Encode each agent's description once (offline, as a vector), encode the user's request on arrival, pick the top few agents whose descriptions are closest to the request. No LLM call at request time, scales to hundreds of agents.
- **Supervisor LLM.** A small "picker" model reads the conversation state and the list of agents, returns the chosen one with a rationale. Clean and auditable, but costs one extra LLM call per turn.

In practice, similarity-match to prefilter down to the top three, then either let the supervisor pick one or fan out to all three.

### Stage two, pick among candidates

If the prefilter returned one clear winner, use it. If it returned 2-3 plausible candidates, either:

- Fan out to all candidates, rank the results at the end (the A/B-testing path, every request becomes a free experiment), or
- Pick based on past performance, each agent has a track record on similar requests, pick the one with the best record.

The "based on past performance" approach has a subtle trap. If the router only ever picks the agents with good records, new agents never get tried and never build a record. A fraction of traffic always has to go to under-tested agents on purpose, just to keep learning. Same logic e-commerce sites use when they still occasionally show an untested product, they need the data more than they need the short-term revenue.

### Confidence bands matter

"Plausibly" isn't binary, the router produces a confidence score per candidate. Three tiers of response:

- **High confidence in one candidate**, just use it.
- **Medium confidence across 2-3 candidates**, fan out and rank.
- **Low confidence across the board**, refuse. Hand back to the intake agent with a note to ask a clarifying question. Better to re-ask than route to the wrong specialist.

Two operational concerns ride along. **Compound requests** ("dinner and a show") decompose into plan steps, each step routes independently through the same two-stage process above, each node in the plan DAG is its own evaluable unit (same pattern the demo already uses for scout fan-out, generalized to the top-level agents). **Handoff cycles** (agent A routes to B which routes back to A) are sometimes legitimate but shouldn't run unbounded, a per-conversation hop cap stops runaway cases.

## Q3. What breaks in the current design, and what would you change? {#q3}

Three categories: things that already scale fine, things that need a component swap but keep the same pattern, and things that don't exist yet.

### What already scales fine

- The fan-out primitive (LangGraph's `Send`). It already dispatches scouts in parallel, 20 workers works the same as 5.
- Config-driven agent and worker definitions. Just more rows.
- JSON-LD conversation export and import.
- Readiness check, runtime override mechanism, pre/post-processor tool pattern.

### What gets swapped for a production equivalent (same pattern, different implementation)

- **Embedded graph database to managed graph database.** Oxigraph is in-process and allows only one writer at a time, fine for a demo, wrong for production. Swap is a managed graph database (GraphDB, Apache Jena Fuseki, Stardog). Query language (SPARQL) is identical, queries port as-is, only the connection string changes.
- **File-per-request audit logs to a real log pipeline.** Today every request writes a file into `logs/`. Works for hundreds of requests, fails at thousands per minute (filesystem limits, no search, no retention). Swap is a real logging stack (Elasticsearch + Kibana, Grafana Loki, or shipping the same JSON lines to object storage with a search index on top). Format doesn't change, destination does.
- **Single-slot compiled-graph cache to per-agent cache.** The orchestrator is cached with one slot today, any settings change throws it out and rebuilds everything. With 20 agents that's expensive. Production version caches each agent's subgraph separately, keyed on that agent's provider/model/prompt version, stored in Redis so multiple server instances share.
- **Process-memory runtime overrides to shared store.** Today the runtime override storage is in the Python process. For a single-tenant demo that's fine, for multi-tenant it's wrong (all tenants share state), and for multiple server instances it's wrong (each server has its own copy). Swap is tenant-scoped overrides in a shared store (Redis hash, Postgres row) visible to every instance.
- **In-process queue to message broker.** Existing async queue for fan-in works only within one process. Swap for Redis Streams, Kafka, or RabbitMQ when fan-in needs to survive a restart or span multiple servers.
- **LangChain tool decorators to a standardized tool contract.** Today tools are Python functions decorated by LangChain. When we expose tools to third-party systems (someone else's agent wanting to call our scouts), we want a stable contract that's not tied to our agent framework. Model Context Protocol (MCP) is the emerging standard, tools get declared as JSON-RPC endpoints.
- **Single-process server to workers behind a load balancer.** Standard web-service deployment pattern.

### What doesn't exist yet and has to be built

- **The two-stage router from Q2.** Nothing like it today, just hard-coded if-statements.
- **Performance-tracked routing with exploration.** Needs storage for per-agent track records, and a selection policy that balances picking winners with trying new ones.
- **Rate limiting per (tenant, agent) pair.** A runaway loop in one agent shouldn't saturate the provider rate limit and block every other tenant. A rate limiter that tracks requests per second for each (tenant, agent) pair, stored in Redis so it's shared across server instances.
- **Shadow mode.** Run a new agent alongside the chosen one, log both results, deliver only the chosen one to the user. Safe way to collect data on a new agent before giving it real traffic.
- **Canary rollout.** Config-driven, "send 5% of requests to the new version". Standard deployment pattern, just needs to be wired into the router.
- **Cross-vendor judge panel for quality scoring.** Covered in [§B]({{ '/quality.html#q2' | relative_url }}).
- **Multi-tenant graph isolation.** Every SPARQL query gets a tenant filter, every node in the graph carries a tenant identifier. Straightforward to design for, harder to retrofit.
- **Agent lifecycle management.** CRUD on agents, add, remove, disable, migrate across schema versions. Today this is "edit YAML, restart". Production wants an admin API with audit trail and rollback.
- **Hierarchical supervisors.** At 20 agents a flat supervisor gets slow and noisy. Break into sub-teams by domain (venue, event, lodging, transport), top-level supervisor routes to a sub-supervisor, which routes to a worker. Two hops per request, but each hop picks from 3-5 candidates instead of 20.
- **Per-agent observability.** At 20 agents there's no single useful system dashboard. Each agent gets its own error budget (how often it's allowed to fail before the alert fires), its own cost ceiling, its own latency histogram, its own page-the-team-that-owns-it logic.
- **Tests that scale.** Three new kinds. Contract tests, does agent A's output satisfy the schema agent B reads from? Domain canary conversations, known-good end-to-end scenarios per domain, re-scored on every change. Golden-output diffs, when a prompt changes, show what the structured output difference is before merging.
- **Ontology versioning.** RDF vocabulary will evolve (renames, new required fields). Old conversations have to keep working. Each conversation (or its graph subset) gets tagged with the schema version it was written under. Gateway/load balancer inspects that tag at the edge and routes the request to a service instance running the matching ontology version, blue/green style. New service versions ship as new instances alongside the old ones, not on top of them. Old instances stay running until their conversations drain or get migrated. New code never carries read-shims for legacy shapes, the old code is still running, handling old shapes on its own.

### Infrastructure-level scaling decisions

Separate from the app-level work, a set of platform calls has to get made before the system can handle real throughput without the infra exploding or cost drifting.

- **Event bus with a mutex around shared mutable state.** A torus-flow topology (requests fan out to workers, partial results fan back through a broker, final consolidation happens on the way out) lets us scale writers independently from readers. Anything that mutates cross-request state (per-tenant overrides, ontology version tags, pricing-registry snapshots) goes through a mutex, either a distributed lock in the kv store or a single-writer actor per key.
- **State in Redis / kv cache, not in Python process memory.** Runtime overrides, orchestrator cache, rate-limiter buckets, session lineage all move to a shared kv layer. Gives us horizontal scaling for free (any instance can serve any request), and gives ops a single surface to flush or inspect when something's off.
- **FIFO dispatch ordering per-tenant and per-conversation.** Stream-driven throughput without ordering guarantees produces race conditions where turn N+1 can clobber turn N's state. Each tenant and each conversation gets its own partition key on the broker (Kafka keyed partitions, Redis Streams consumer groups with stream-per-conversation), so within that partition, dispatch is strictly FIFO. Cross-partition, parallelism is unbounded.
- **Provisioned concurrency vs autoscaling, per agent.** Hot-path agents with predictable traffic (the default intake and specialist) get provisioned concurrency, a floor of always-warm workers, so cold starts don't land on user turns. Cold-path agents, long-tail specialists that see traffic once an hour, ride the autoscaler with aggressive scale-to-zero. The config's `slo` block from Q1 is where these targets live, the deployment layer reads them.
- **Backpressure at the broker, not the web tier.** When downstream scoring or retrieval lags, the fan-in broker is where requests queue and age out, not the FastAPI workers. Keeps the user-facing latency bounded to the broker's age-out policy rather than whatever the slowest scout is doing today.
