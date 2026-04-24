---
layout: design
title: Cost attribution and billing (§D)
heading: Cost attribution and billing
description: "Design notes answering PDF §D: different models at different price points per agent, accurate cost-per-conversation, and exposing usage data for client-facing billing dashboards."
lede: Design notes answering PDF §D. Three questions, three answers.
active_page: cost.html
permalink: /cost.html
toc:
  - href: "#q1"
    label: "Q1. Different price points"
  - href: "#q2"
    label: "Q2. Cost-per-conversation"
  - href: "#q3"
    label: "Q3. Billing dashboards"
---

## Q1. How would you handle different models at different price points per agent? {#q1}

Most of this already works in the demo. Every agent declares its provider and model in the config. `PUT /settings` lets you change an agent's provider or model at runtime without editing files or restarting. The pricing table (`app/domain/model_pricing.py`) is keyed on `(provider, model)`, and the `/cost` endpoint applies the per-agent rate to each agent's token totals. Adding a new model with its own price is a one-line registry change today.

What changes for production:

### Prices move out of code into a table

Prices change. Having them hardcoded in a Python module means every price adjustment needs a deploy, and there's no audit trail of what rate applied when. Production version is a pricing table in Postgres (or whatever primary database the billing system uses), with an `effective_from` and `effective_to` on each row so historical costs can be recomputed from the rate that was actually in effect at the time.

### More rate columns per model

Today we track input-token and output-token prices. That's not enough at real billing accuracy:

- **Cached-input pricing.** Anthropic and Google both offer roughly a 90% discount on input tokens that are cache hits (repeated prompt prefixes the provider has already processed). If we price cached tokens at the normal input rate, heavy-cache workloads get overbilled by 3-10x. The provider's API response tells us how many tokens were served from cache, pricing table needs a separate column for that rate, cost math splits accordingly.
- **Reasoning/thinking tokens.** Claude's extended thinking and Gemini's reasoning mode both charge for internal reasoning tokens that aren't in the visible output. Provider itemizes them on the response, they need their own rate column.
- **Tool-use tokens.** When a model calls a tool, the tool definition itself costs tokens the provider bills for, often at the input rate but not always.

Each gets its own column on the pricing row and its own line on the per-call usage record, so the invoice itemizes them rather than silently folding them into input.

### Tier-aware pricing

At scale, not every tenant pays the same rate for the same model. Enterprise contracts negotiate lower rates. Volume customers hit discount tiers. Some customers bring their own provider account (BYOK) and we just bill a service fee on top. Table's key extends from `(provider, model)` to `(provider, model, tier)`. Tier is resolved per tenant from the contract record at the moment a call is priced.

## Q2. How would you calculate cost-per-conversation accurately? {#q2}

The demo has the right data model and the wrong read path. The `/cost` endpoint's own docstring is honest about this:

> *Pricing is computed from the current orchestrator config + runtime overrides, the active (provider, model) rate is applied to every prior token for that agent. Per-call routing history isn't persisted, so the numbers are demo-grade rather than exact billing truth.*

That sentence is the structural bug. If a customer's conversation happened yesterday when Claude Haiku cost $X, and today we've switched that agent to a different model costing $Y, today's `/cost` retroactively computes yesterday's conversation at $Y. The bill changes under the customer. Not acceptable for real billing.

### Fix: snapshot the rate at write time, not at read time

When a call happens, the pricing row that was in effect for that call gets frozen onto the usage record alongside the token counts (input rate, output rate, cached rate, reasoning rate, tool rate, the provider and model that actually served the call, a timestamp). `/cost` becomes a sum over stored rates rather than a lookup against the current table. Current prices never touch historical cost.

### A few other things needed for billing-accurate

**Persist provider and model per call, not just per agent.** Today the `:TokenUsage` node records which agent made the call. If that agent's model changed mid-conversation (runtime override, A/B rollout), the historical record can't reconstruct what actually served each call. Add `:provider` and `:model` to every usage record.

**Split token counts by type.** Combined with Q1's rate columns, each usage record carries separate counts for normal input, cached input, output, reasoning, and tool tokens. Cost math multiplies each count by its own rate.

**Make usage events idempotent.** Every usage record gets a stable event ID at write time. If something retries a provider call (provider SDK auto-retries on 5xx, our own code might retry after a network blip), retry uses the same event ID. Billing layer deduplicates on event ID before summing. Without this, a network blip turns into a double-charge.

**Reconcile against provider invoices.** Providers send monthly usage reports. A monthly batch job pulls Anthropic, OpenAI, and Google's own usage exports and joins them against our usage records. Any tenant whose computed cost drifts from our share of the provider's bill by more than a threshold gets flagged for finance review. Without this, any systemic bug (a cache-hit field we're missing, a tier we're mispricing) grows silently until the end-of-month bill arrives and doesn't match.

**Multi-currency.** If any tenant pays in non-USD, currency and FX rate both get snapshotted onto the usage record at write time. Same reason as pricing, the rate in effect at the time of the call is what matters, not today's.

None of this changes the `/cost` endpoint's external signature. Read path is still "sum over usage records". What changes is what those records carry and when the rate lookup happens.

## Q3. How would you expose usage data for client-facing billing dashboards? {#q3}

Three surfaces, each for a different audience and use case.

### REST rollup endpoints

`/conversations/{id}/cost` is the leaf endpoint we already have. The missing tiers above it:

- `/billing/users/{id}/usage?from=&to=&granularity=day|week|month`, per-user cost, time-series, for the user's own dashboard.
- `/billing/workspaces/{id}/usage?...`, same shape at a workspace level for team bills.
- `/billing/tenants/{id}/usage?...`, tenant-level aggregation for B2B billing.

Each returns a time-series at the requested granularity, grouped by agent and by model. All three are backed by the same SPARQL sum over the stored usage records the demo already persists, they just add the `tenant`, `user`, or `workspace` filter clause.

### Export formats

Usage endpoints also accept format parameters:

- CSV for accounting imports (finance teams want to reconcile against their internal GL).
- JSON-LD for audit (reuses the same serialization the demo already uses for conversation export).

### Materialized invoices

Every month on the period close, a batch job rolls usage up into a frozen invoice document per tenant (`/billing/tenants/{id}/invoices/{period}`). Once materialized, the invoice never recomputes, it's the source of truth for billing disputes. Usage records can still be added after close (delayed reconciliation, adjustments), but they go onto the next period's invoice, not back into the closed one.

### Usage event stream for real-time consumers

On top of the graph writes, each LLM call also publishes a usage event onto a broker (Kafka, Redis Streams, or a managed equivalent). Event carries everything needed to reconstruct a billable unit: event ID, tenant, user, conversation, agent, provider, model, token counts by type, rate snapshot, computed cost, currency, timestamp, request ID. Consumers subscribe for different reasons:

- A data warehouse (ClickHouse, BigQuery, Snowflake) ingests the stream for analytics and ad-hoc queries. Finance running their own reports rather than waiting on custom endpoints.
- Invoice-sync pipeline (Stripe's usage-based billing, or equivalent) posts events directly to the billing provider so invoices reflect real usage without our code having to model the billing provider's data structures.
- Live tenant dashboard gets events pushed over websocket for real-time "cost-so-far-today" displays without polling.

Event-sourced billing is what lets an invoicing dispute actually get resolved. "Show me every call on 2026-04-24 between 14:00 and 15:00 UTC for tenant X" becomes a stream replay, not a reconciliation of three different aggregate reports.

### Prometheus metrics

Same counters that feed the graph also get exposed on `/metrics` (cost per agent, cost per model, cost per tenant, cache-hit rates, reasoning-token fraction). Grafana and the existing ops dashboards read these directly so time-series charting doesn't need a separate data pipeline.

### Admin-side views

Beyond what the customer sees, operator dashboard needs: per-tenant margin (what we paid the provider vs what the tenant pays us), outlier conversations (which single sessions cost unusually much), cache-hit rates per agent (drops in cache hits spike cost quickly and are usually the first sign a prompt change broke caching).

Tooling is well-understood: Grafana + Prometheus for time-series, ClickHouse for event storage and ad-hoc analytics, the broker of choice for the stream. The interesting engineering is the write path in Q2 that makes the data accurate in the first place.
