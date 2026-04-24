from app.domain.requirement_relation import RequirementRelation
from app.domain.strict_model import StrictModel


class RequirementDraft(StrictModel):
    requirement_type: str
    relation: RequirementRelation
    label: str
    normalized_value: str
    source_text: str
    confidence: float = 1.0
