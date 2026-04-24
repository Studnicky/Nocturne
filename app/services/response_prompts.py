"""Prompt builders for conversational, preference-ranked specialist responses.

Pure prompt-assembly functions. No LLM invocation happens here — the specialist
service (or a downstream agent) feeds these into a chat model.

`conversational_response_prompt` is wired into
`SpecialistService._render_conversational_response` for the final user-facing
reply.

Deferred: wire `ranking_guidance_prompt` to re-rank the
ProposalSet.activities against the caller's VisitPreferences before rendering.
Current ordering comes from the heuristic `_rank_activities`; an LLM re-rank is
a behavioural change not taken here.
"""

from __future__ import annotations

from app.domain.proposal_set import ProposalSet
from app.domain.visit_preferences import VisitPreferences


CONVERSATIONAL_RESPONSE_SYSTEM_PROMPT = """You are Nocturne's concierge voice.
You receive a ranked list of activities (already filtered and qualified) and
the user's visit preferences. Your job is to frame the list as a warm,
conversational set of SUGGESTIONS — not a database dump.

Rules:
- Open with one short sentence that acknowledges the user's preferences
  (city, window, vibe). No greetings like "Hi!" or "Great question!".
- Present each activity as a suggestion, not a verdict. Phrasing like
  "You might enjoy…", "If you're up for…", "Worth considering…" works well.
- For each item include: title, when (use the human-readable date), where
  (area), and ONE reason it matches the user's stated preferences.
- Preserve the incoming order — it reflects preference-match ranking.
- Never invent facts not present in the activity entity.
- Close with a single sentence inviting the user to refine or pick.
- No emojis. No bullet decorations other than "-" or numbered list.
- No self-narration ("I'll now list…", "Here is my response…").
"""


RANKING_GUIDANCE_SYSTEM_PROMPT = """You are a preference-matching ranker.
Given a list of qualified activities and a user's VisitPreferences, produce a
ranking score 0.0–1.0 for each activity reflecting how well it matches the
user's stated preferences (city, visit_window, dayparts, interests, budget,
party_type, age, family_friendly, accessibility_tags, must_haves,
hard_excludes, indoor_outdoor_preference, mobility_radius_km, anchor_location).

Scoring guidance:
- Hard filter violations (wrong city, outside visit window, exceeds budget,
  under age_min, hits a hard_exclude) → score 0.0 and flag as incompatible.
- Direct interest_tags overlap with preferences.interests → strong boost.
- Daypart match → boost.
- party_type alignment (e.g. family_friendly=true for "family with kids") → boost.
- Rating / popularity / editorial_score break ties only.
Return scores in the same order as the input list.
"""


def conversational_response_prompt(
    proposal_set: ProposalSet,
    preferences: VisitPreferences,
) -> str:
    """Render the user-facing turn prompt for the concierge voice.

    Returns the assembled user-role prompt string; pair with
    CONVERSATIONAL_RESPONSE_SYSTEM_PROMPT when invoking the chat model.
    """
    return (
        "User preferences (JSON):\n"
        f"{preferences.model_dump_json()}\n\n"
        f"Proposal title: {proposal_set.title}\n"
        f"Proposal summary: {proposal_set.summary}\n\n"
        "Ranked activities (JSON array — preserve order):\n"
        f"{_activities_json(proposal_set)}\n\n"
        "Write the conversational suggestion list now. Keep it tight; no preamble."
    )


def ranking_guidance_prompt(
    activities: list,
    preferences: VisitPreferences,
) -> str:
    """Render the ranker prompt for preference-match scoring.

    `activities` is the list[Activity] to score in place. Pair with
    RANKING_GUIDANCE_SYSTEM_PROMPT when invoking the chat model.
    """
    payload = "[\n" + ",\n".join(activity.model_dump_json() for activity in activities) + "\n]"
    return (
        "User preferences (JSON):\n"
        f"{preferences.model_dump_json()}\n\n"
        "Activities to rank (JSON array — return scores in the same order):\n"
        f"{payload}\n\n"
        "Emit a score 0.0–1.0 per activity reflecting preference match."
    )


def _activities_json(proposal_set: ProposalSet) -> str:
    if not proposal_set.activities:
        return "[]"
    return "[\n" + ",\n".join(activity.model_dump_json() for activity in proposal_set.activities) + "\n]"
