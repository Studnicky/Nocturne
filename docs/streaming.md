---
layout: design
title: Streaming architecture (§A)
heading: Streaming architecture
description: "Design notes answering PDF §A: how we'd add real-time streaming, how we'd buffer tokens into sentence-level chunks, and how we'd guarantee chunk ordering."
lede: Design notes answering PDF §A. Three questions, three answers.
active_page: streaming.html
permalink: /streaming.html
toc:
  - href: "#q1"
    label: "Q1. Transport"
  - href: "#q2"
    label: "Q2. Sentence buffering"
  - href: "#q3"
    label: "Q3. Ordering"
---

## Q1. How would you stream tokens from the LLM to the client (WebSocket, SSE, or other)? {#q1}

SSE. It runs over plain HTTP, goes one way (server to client), reconnects automatically in the browser through `EventSource`, and matches the wire format most LLM providers already use on their streaming APIs. FastAPI has it out of the box with `sse-starlette`, which handles the framing, disconnect detection, and the periodic keepalive pings proxies need so they don't time out on long generations.

WebSocket isn't worth it here. We'd get bidirectional framing, custom reconnect logic, and sticky-session headaches for no real win, because the client has nothing to send mid-stream on a turn-based conversation. If push-to-talk cancel or mid-turn control ever becomes a feature, we add WebSocket for that specific channel. We don't replace SSE with it.

On the producer side, LangGraph already exposes `astream_events`, which emits typed events (`on_llm_new_token`, `on_chain_start`, `on_chain_end`, `on_tool_start`, `on_tool_end`) across every provider adapter. Those events go onto a bounded async queue, the SSE handler reads from the queue, framed events go to the client. The adapter pattern is the same one I already built in the pre-existing nodejs scaffold, synoma, which normalizes each provider's streaming envelope into a single `{content, delta, finishReason}` shape. LangGraph does the normalization here, SSE does the transport.

## Q2. How would you buffer tokens into sentence-level chunks for a downstream consumer (e.g., a TTS engine)? {#q2}

Streaming is an output-side concern. Input is delimited by the user hitting Send, and that's it. The useful delimiters on the output side come from the producer:

- End of stream. LangGraph's `on_chain_end`, the same signal the scaffold surfaces as `finishReason: "stop"`. Always force-flush, whatever's in the buffer is the tail of what's being said.
- Agent handoff. `concierge_intake` finishes, `specialist_plan` starts. Clean break, flush what intake said, start a new chunk for the specialist.
- Tool boundary. A scout subgraph starts or finishes. Semantics change across the boundary, don't merge.

A consumer that flushes only on those three already produces decent chunks for most turns.

The harder case is inside a single agent's output, when one agent streams a multi-sentence paragraph and TTS needs it broken into prosodic units before the paragraph ends. A few strategies worth considering, roughly in order of sophistication:

**Fixed-size chunks.** Emit every N tokens or M characters. Simplest, cuts mid-word, unusable for TTS, fine only for a progress indicator.

**Debounce chunking.** LLM token arrival is bursty: short runs of tokens separated by natural pauses the model takes between thoughts. Emit whatever is buffered after X milliseconds of inter-token silence, with a hard ceiling (Y ms) so a never-pausing model doesn't hang the downstream. Two knobs, and it adapts to the model's own cadence without any linguistic work. Breaks on models that never pause.

**Regex on punctuation.** Flush on `.` `!` `?` newline, with a lookbehind for abbreviations. Cheap and synchronous, wrong on almost anything nontrivial ("Dr. Smith", "Washington, D.C.", URLs, numerals). Fallback only.

**NLP-aware sentence detection.** A real linguistic tokenizer that knows what a sentence is. A few options:
- **pySBD**. Rule-based, fast, multi-language, designed for exactly this. Easiest upgrade from regex.
- **spaCy's Doc.sents**. Model-based and accurate, but loads a 50-500MB language model and adds real latency per call. Overkill unless spaCy is already in the stack.
- **NLTK PunktSentenceTokenizer**. Classical, trained on newspaper text, middle weight.
- **syntok**. Rust-backed, fast, good on streaming input.

The realistic production shape is a hybrid: a debounce timer and an NLP detector both watch the buffer, whichever fires first wins, a hard ceiling backstops both, stream-end forces a final flush.

Different downstreams want different chunk shapes, so two consumers read off the same token queue with different flush rules. One reads raw tokens for a progress UI, the other reads through the debounce+NLP layer for TTS or captions. They emit different SSE event types (`token`, `chunk`, `sentence`), the client subscribes to whichever it needs. If a slow consumer can't keep up, the slow queue drops oldest and emits a `gap` event so the client knows it missed content. Producer keeps running, audit log stays complete, only the presentation drops.

## Q3. How would you ensure chunks are delivered in strict order? {#q3}

Every event carries an order number plus a small metadata tuple (producer id, parent event id, whatever else the consumer needs to reconstruct order). The order number goes on the SSE `id:` field, that's the wire-level sequence. The tuple sits in the event payload.

**Single producer, single client.** Server keeps a per-connection counter, increments on every event, writes it to `id:`. Inside one TCP connection this is redundant because TCP is already FIFO, but it matters on reconnect. `EventSource` automatically sends the last seen sequence back as a `Last-Event-ID` header, server replays from that sequence forward. A small server-side ring buffer of the last N events per connection supports the replay.

If the client was gone long enough that its last-seen sequence has aged out of the ring, server sends a `resync` event telling the client to re-fetch state via REST instead of continuing the stream. Explicit degradation beats silent data loss.

**Multiple producers, single client** (the fan-in case, scout subgraphs writing partial results into a merged stream). Each producer's private counter isn't enough, two producers at counter 5 can't agree on which came first. Fix is a shared ordering rule: every producer, when emitting, picks a counter one greater than both its own last value and the highest it's seen from any other producer. The tuple becomes `(global_seq, producer_id, local_seq)`. Global sequence is what the merger sorts on, producer id breaks ties, local sequence preserves each producer's own causality. The merger sorts by `global_seq` and writes a dense monotonic integer to the wire `id:`. Internal tuple never hits the wire.

That rule is the minimum needed for our case. Heavier schemes exist, where each producer tracks a list of counters one per peer so it can tell which events were concurrent vs causally related, but those only matter when the consumer needs to tell concurrent from causal, and for a browser streaming tokens that's overkill.
