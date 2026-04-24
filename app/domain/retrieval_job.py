from app.domain.agent_role import AgentRole
from app.domain.retrieval_status import RetrievalStatus
from app.domain.strict_model import StrictModel


class RetrievalJob(StrictModel):
    worker: AgentRole
    source_site: str
    query: str
    status: RetrievalStatus
    documents_ingested: int = 0
    activities_ingested: int = 0
    error: str | None = None
