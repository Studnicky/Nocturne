import logging
from enum import Enum


_logger = logging.getLogger(__name__)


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

    @classmethod
    def from_worker_name(cls, name: str) -> "AgentRole":
        """Compatibility shim for YAML-declared scouts not present in the enum.

        Scout worker names are sourced from configuration and may drift ahead
        of the enum (new scout added to YAML before the enum is extended).
        This resolver attempts a direct enum lookup first, and falls back to
        SYSTEM with a warning so that unknown workers are still attributable
        rather than hard-crashing the caller.
        """
        try:
            return cls(name)
        except ValueError:
            _logger.warning(
                "AgentRole.from_worker_name: unknown worker '%s', falling back to SYSTEM",
                name,
            )
            return cls.SYSTEM
