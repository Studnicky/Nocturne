from app.domain.strict_model import StrictModel


class UserMessageRequest(StrictModel):
    content: str
