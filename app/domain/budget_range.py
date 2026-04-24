from app.domain.strict_model import StrictModel


class BudgetRange(StrictModel):
    min_amount: float | None = None
    max_amount: float | None = None
    currency: str = "USD"
