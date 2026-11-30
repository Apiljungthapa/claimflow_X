from decimal import ROUND_HALF_UP, Decimal
from typing import Annotated

from pydantic import Field, PlainSerializer

CENT = Decimal("0.01")

# Exact Decimal internally, plain JSON number on the wire (easy for charts / formatting)
Money = Annotated[Decimal, PlainSerializer(float, return_type=float, when_used="json")]
MoneyIn = Annotated[Decimal, Field(ge=0, max_digits=12, decimal_places=2)]


def q(value: Decimal) -> Decimal:
    return value.quantize(CENT, rounding=ROUND_HALF_UP)


def usage_pct(spent: Decimal, budget: Decimal | None) -> float | None:
    """Spent as % of budget (one decimal). None when there is no budget."""
    if not budget:
        return None
    return float((spent * 100 / budget).quantize(Decimal("0.1"), rounding=ROUND_HALF_UP))
