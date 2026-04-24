from enum import Enum


class AgentRole(str, Enum):
    CONCIERGE_INTAKE = "concierge_intake"
    PROPOSAL_SPECIALIST = "proposal_specialist"
    EVENT_SCOUT = "event_scout"
    VENUE_SCOUT = "venue_scout"
    EDITORIAL_SCOUT = "editorial_scout"
    ANTHROPIC_WEB_SCOUT = "anthropic_web_scout"
    GEMINI_WEB_SCOUT = "gemini_web_scout"
    MAPS_OR_GEO_SCOUT = "maps_or_geo_scout"
    SYSTEM = "system"
