"""Past line items, for reuse in a new document."""

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.api.schemas import RecordId
from invoice_machine.database import get_session
from invoice_machine.rate_limit import limiter
from invoice_machine.service.line_history import MAX_PAST_LINES, past_line_items

router = APIRouter(prefix="/api/line-history", tags=["invoices"])


class PastLineSchema(BaseModel):
    """A line billed before, at its latest price."""

    description: str
    unit_type: str
    unit_price: str
    currency_code: str
    last_used: str
    times_used: int
    client_name: str | None = None
    same_client: bool


@router.get("", response_model=list[PastLineSchema])
@limiter.limit("120/minute")
async def list_past_lines(
    request: Request,
    q: str = Query("", max_length=200, description="Words the description must contain"),
    client_id: RecordId | None = Query(None, description="List this client's lines first"),
    currency_code: str | None = Query(None, max_length=3),
    limit: int = Query(8, ge=1, le=MAX_PAST_LINES),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """Distinct past line items with their latest price, in one currency."""
    try:
        return await past_line_items(
            session, query=q, client_id=client_id, currency_code=currency_code, limit=limit
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
