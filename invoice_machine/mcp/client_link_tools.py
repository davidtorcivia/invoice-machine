"""MCP tools for the link to a document's client page."""

from __future__ import annotations

from mcp.server.mcpserver.exceptions import ToolError

from invoice_machine.database import BusinessProfile
from invoice_machine.service import stripe_links
from invoice_machine.service.invoices import InvoiceService

from .annotations import ADDITIVE_IDEMPOTENT, DESTRUCTIVE
from .context import get_session, mcp


async def _link(invoice_id: int, *, replace: bool) -> dict:
    async with get_session() as session:
        invoice = await InvoiceService.get_invoice(session, invoice_id)
        if not invoice:
            raise ToolError(f"Invoice {invoice_id} not found")
        profile = await BusinessProfile.get_or_create(session)
        return await stripe_links.create_client_link(session, profile, invoice, replace=replace)


@mcp.tool(annotations=ADDITIVE_IDEMPOTENT)
async def create_client_link(invoice_id: int) -> dict:
    """
    Get the link to an invoice's or quote's web page, creating it if there is none.

    The client can read the document there without a login, download the PDF, pay by
    card when online payments are on (``can_pay``), and accept or decline a quote. A
    draft shows "not available yet" until it is emailed or marked as sent. An existing
    link is also the ``payment_link_url`` of get_invoice.
    """
    return await _link(invoice_id, replace=False)


@mcp.tool(annotations=DESTRUCTIVE)
async def replace_client_link(invoice_id: int) -> dict:
    """
    Give an invoice or quote a new client link and turn the old one off.

    For a link that reached the wrong person. The old link stops working at once, also
    in emails and PDFs the client already has, so the new one has to be sent to them.
    """
    return await _link(invoice_id, replace=True)
