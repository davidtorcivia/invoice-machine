"""Creating and replacing the link to a document's client page (see api/pay.py)."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.api.schemas import RecordId
from invoice_machine.database import BusinessProfile, get_session
from invoice_machine.rate_limit import limiter
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.stripe_links import create_client_link

router = APIRouter(prefix="/api/invoices", tags=["invoices"])


class ClientLinkResponse(BaseModel):
    """The link to a document's client page."""

    invoice_id: int
    url: str
    # Whether the client can pay by card there.
    can_pay: bool
    # Set when the link works but starting a payment from it did not.
    warning: str | None = None


async def _link(session: AsyncSession, invoice_id: int, *, replace: bool) -> dict:
    invoice = await InvoiceService.get_invoice(session, invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    profile = await BusinessProfile.get_or_create(session)
    try:
        return await create_client_link(session, profile, invoice, replace=replace)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc))


@router.post("/{invoice_id}/client-link", response_model=ClientLinkResponse)
@limiter.limit("60/hour")
async def create_link(
    request: Request, invoice_id: RecordId, session: AsyncSession = Depends(get_session)
) -> dict:
    """Give an invoice or quote its client link; repeating the call returns the same one."""
    return await _link(session, invoice_id, replace=False)


@router.post("/{invoice_id}/client-link/replace", response_model=ClientLinkResponse)
@limiter.limit("60/hour")
async def replace_link(
    request: Request, invoice_id: RecordId, session: AsyncSession = Depends(get_session)
) -> dict:
    """Issue a new client link; the old one stops working at once."""
    return await _link(session, invoice_id, replace=True)
