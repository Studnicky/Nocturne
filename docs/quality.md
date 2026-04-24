---
layout: design
title: Conversation quality scoring (§B)
heading: Conversation quality scoring
description: "Design notes answering PDF §B: what criteria we'd score on, LLM vs rule vs hybrid, and how to score at scale without blocking conversation flow."
lede: Design notes answering PDF §B. Three questions, three answers.
active_page: quality.html
permalink: /quality.html
toc:
  - href: "#q1"
    label: "Q1. Criteria"
  - href: "#q2"
    label: "Q2. LLM vs rule vs hybrid"
  - href: "#q3"
    label: "Q3. Scoring at scale"
---

## Q1. What criteria would you score on? {#q1}

Four independent signals, each meaningful on its own, plus a rolled-up score on top. They catch different kinds of failure, so no single signal can look fine while the system is actually broken.

### Proposal-to-ask match

Three ways to check whether the returned proposals actually matched what the user asked for:

- **Re-run the filters.** The specialist claims to have applied hard filters (only this city, only in the date range, only under this budget, nothing the user excluded). After the conversation, the evaluator re-runs those same filter queries against the proposals. Any activity that should've been filtered out but wasn't is a bug, not a quality dip, count those as bugs.
- **Were the activities on-topic?** "User asked for galleries and quiet dinners, did we return galleries and quiet dinners?" This is the subjective one, a judge model reads the preferences and the proposals and rates how well they line up.
- **Are the activities actually in the sources we cited?** Each proposed activity carries a list of source documents. The evaluator checks whether the venue name (or its URL-friendly version, like "the-standard-high-line") actually shows up in those sources. If it's a direct string match, done. If the source paraphrases, judge model decides.

### Intake-to-handoff efficiency

Turn count on its own is a bad signal. A rich ask ("anniversary dinner, vegetarian partner, one of us has a knee injury, $200 budget") legitimately takes more turns than a simple one. Punishing turn count trains the intake agent to stop asking clarifying questions.

Fix is to group sessions by how complex the ask was (simple, medium, rich) based on how many preference slots got filled, how many exclusions were active, whether special constraints like accessibility or dietary were in play. Then compare the actual turn count against the typical count for that group. Also split the counter in two: turns before the handoff (should drop once saved preferences ship as a feature) and turns after the handoff (a sign of engagement, not waste).

### Cost per useful outcome

Raw dollar cost on its own pulls scoring the wrong way, because cheap conversations are often the worst ones: we skipped scouts, skipped judge calls, used less context. The useful version is cost divided by results: dollars spent divided by how many activities made it through all the filters, or quality score divided by dollars spent. Raw cost above a threshold still matters, just as an alert ("this conversation was weirdly expensive, someone look"), not as a score that drags the aggregate down.

### Direct feedback from the user

Thumbs up and thumbs down per activity and per session. And more useful (because there's more of it, and it's less biased toward complaints), implicit signals: did they tap through to the map, click the reservation link, copy the address, add it to their calendar, linger on the proposal card.

Thumbs are noisy. A single thumbs-up on a brand-new venue shouldn't suddenly make it the top recommendation. Treat each thumb as weak evidence: each vote nudges that activity's score by a small, known amount. Many votes in the same direction add up, one vote doesn't. And never look at the raw thumbs-up percentage without slicing the data, by whether the user finished the conversation or bailed, by logged in or anonymous, by which scout actually produced each proposal. Raw rates lie. Sliced rates tell the truth.

### Two additional signals that don't fit the four above

**Did refinements actually work?** When the user says "make it cheaper" mid-conversation, intake turns that into a structured change ("lower the budget"). The next round of proposals gets checked against the previous round on exactly that dimension: did average price actually drop? When the user says "drop the galleries", did galleries actually disappear from the next round? Pure before-and-after math on the thing the user asked to change. No judge needed for most axes. It's the most reliable signal we can compute because it directly measures whether the system listened.

**Did the user come back?** The hardest signal to fake. Did they return within a week? Within a month? Did they have a second conversation at all? How long was the gap? And the clincher, did things they liked in an earlier conversation show up as starting preferences in a later one (meaning the system actually remembered). Retention is the closest thing to real ground truth a recommendation product has, because the user has to actively decide to come back. Nobody bothers to fake that.

Diversity and novelty (how varied the proposals are, how many unfamiliar venues show up) are deliberately absent from the aggregate. They're not universally good. Some users want variety and would be annoyed by the same three restaurants they've been to. Others explicitly want comfort and their usual spots. Both are legitimate preferences. So we measure variety and novelty, but we scale them by each user's inferred preference (learned from intake language and past engagement) rather than treating "more variety" as always better.

## Q2. LLM-based, rule-based, or hybrid? {#q2}

Hybrid. Each criterion goes to the kind of evaluator that actually fits it.

### Rule-based (just counting and filtering)

Re-running the hard filters. Counting turns and normalizing by complexity group. Cost math. Checking whether the next round of proposals changed in the direction the refinement asked for. Tracking return rates across conversations. These are counters, filters, and arithmetic over data we already persist. Involving an LLM would slow things down, cost money, and add noise without adding accuracy.

### LLM-judged (actual judgment required)

Whether activities match the stated preferences ("galleries and quiet dinners", did we return things that feel like that). Whether paraphrased content in a source document actually supports the claim a proposal is making. These need judgment, not counting.

### Direct user feedback

Thumbs and engagement clicks. Not an LLM, not a rule, the user is the evaluator, we just record and weight.

### Panel of judges, not a single judge

For the LLM-judged parts, the design choice that matters is using three judges, each from a different model vendor (one Anthropic, one OpenAI, one Google) scoring independently against the same rubric with the same output schema. Take the median of their scores so one weird judge can't skew the result. When the three disagree strongly, flag that conversation for a human to eyeball, strong disagreement usually means it's a genuinely tough case, not a clear win or clear miss.

Three known problems with single-judge LLM evaluation, each with a fix:

- A Claude judge tends to like Claude outputs better (same for any single-vendor judge). Fix: judges come from different vendors than the model being judged, and averaging across vendors washes out any one vendor's bias.
- Judges tend to over-rate whichever item is shown first in a list. Fix: shuffle the order each judge sees.
- Judges tend to over-rate longer responses. Fix: cap the target response length in the rubric so length isn't a differentiator.

Rule of thumb, never grade a model's output with the same model that produced it. Self-grading just confirms whatever biases the generator already had.

A single judge (not a panel) is the cheaper fallback on the sampled paths in Q3 where running three judges would be too expensive.

## Q3. How would you handle scoring at scale without blocking the conversation flow? {#q3}

Scoring never touches the request path. Four pieces do the work.

### Run it in the background

When the conversation ends, the server kicks off a scoring job and immediately returns to the user. Their last response has already been sent. In the demo this is literally "start a task after sending the response". At production scale, a real job queue with its own worker pool (Redis + RQ, Celery, or similar) so the scoring workers can scale up on their own without backing up the web servers if there's a backlog.

### Sample, don't score everything

At real traffic we don't grade every conversation. We grade every flagged conversation (hard filters failed, the user thumbs-downed, the cost was unusually high, an explicit complaint came in). For the rest, we grade a sampled slice, maybe one in ten, but we pick the sample carefully so we don't accidentally miss a problem that only affects one slice of users. Specifically, we sample separately from each scout backend, each LLM vendor, first-time-versus-returning users, and each ask-complexity group. A regression that only hits "family-daytime-Brooklyn on OpenAI" will show up in that slice even if the overall average looks fine.

### Share the lookup work

Each criterion has its own evaluator module with the same signature (give it a conversation id, get back a score record). But all the evaluators read from one shared context object built at the start of scoring, which loads the conversation's state, proposals, sources, usage, and feedback once and hands the same snapshot to every evaluator. Otherwise each evaluator would re-query the graph independently, paying the same cost five times and occasionally getting inconsistent data (for instance, thumbs being added mid-evaluation).

### One storage shape

Every evaluator writes into the same kind of node in the graph, a `:QualityScore` record with the conversation id, the evaluator's name, its score (or sub-scores), a timestamp, and an optional pointer into the audit log for explanation. Dashboards only have to know that one shape. Adding a new evaluator tomorrow is just more records, not a schema migration.

### Canary set in CI

Separately from all the above, a canary set of 30-50 fixed conversations with known-good proposal sets (stored as JSON-LD exports that already work with the existing import path) gets re-scored on every prompt or model change. This is the one synchronous piece, and it runs in CI, not in the request path. When the canary scores regress past a threshold, the build fails and the change can't ship. Everything else is after-the-fact scoring. The canary is the only piece that catches regressions before users see them.
