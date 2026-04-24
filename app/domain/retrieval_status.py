from enum import Enum


class RetrievalStatus(str, Enum):
    """Outcome status for a retrieval aggregation across scout sources.

    Semantics:
      - PENDING: retrieval has been dispatched but not yet aggregated.
      - SUCCESS: every contributing source produced at least one qualified activity.
      - FAILED:  zero qualified activities across all sources.
      - PARTIAL: some sources produced qualified activities, others did not.
                 Indicates a degraded-but-usable aggregation the caller may
                 still surface while flagging the gap.
    """

    PENDING = "pending"
    SUCCESS = "success"
    FAILED = "failed"
    PARTIAL = "partial"
