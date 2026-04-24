from app.domain.strict_model import StrictModel


class SourceDocument(StrictModel):
    id: str
    source_site: str
    source_url: str
    fetched_at: str
    query_used: str
    raw_text: str
    http_status: int | None = None
    content_hash: str
    extractor_name: str
    ingest_batch_id: str
    conversation_id: str
