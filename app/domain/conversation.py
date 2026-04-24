from __future__ import annotations

from pydantic import Field

from app.domain.message import Message
from app.domain.strict_model import StrictModel
from app.domain.trip_state import TripState


class Conversation(StrictModel):
    id: str
    history: list[Message] = Field(default_factory=list)
    state: TripState = Field(default_factory=TripState)
