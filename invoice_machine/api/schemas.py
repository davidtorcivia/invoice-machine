"""Shared Pydantic schemas used across API modules."""

from decimal import Decimal
from typing import Annotated

from pydantic import BaseModel, Field, field_validator

from invoice_machine.service.common import normalize_unit_price

# SQLite integers are 64-bit; a larger one overflows in the driver as a 500.
MAX_DB_INTEGER = 2**63 - 1
RecordId = Annotated[int, Field(ge=0, le=MAX_DB_INTEGER)]
# Times the page size this still fits, and no list is near this long.
MAX_PAGE = 1_000_000_000


class LineItemCreate(BaseModel):
    """Line item input schema for invoices and recurring schedules."""

    description: str = Field(..., min_length=1, max_length=2000)
    # Decimal to support fractional hours (e.g. 1.5, 0.25).
    quantity: Decimal = Field(Decimal("1"), gt=0, le=10000)
    unit_type: str = Field("qty", pattern="^(qty|hours)$")
    unit_price: str
    sort_order: int = Field(0, ge=0, le=MAX_DB_INTEGER)

    @field_validator("unit_price", mode="before")
    @classmethod
    def coerce_unit_price(cls, v):
        """Accept numeric or string input the service layer would accept.

        Stored as a string so the service layer's ``Decimal(str(...))`` round-trips
        exactly.
        """
        return str(normalize_unit_price(v))
