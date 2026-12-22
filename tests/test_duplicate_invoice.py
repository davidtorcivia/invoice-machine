"""Duplicating an invoice or quote into a new draft."""

from datetime import date
from decimal import Decimal

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from invoice_machine.database import Invoice
from invoice_machine.mcp import client_tools, invoice_tools
from invoice_machine.service.clients import ClientService
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.payments import PaymentService


async def _bill(session, client, day, lines, currency="USD", **fields):
    """An invoice with ``lines`` as (description, price) or (description, price, unit)."""
    return await InvoiceService.create_invoice(
        session,
        client_id=client.id if client else None,
        issue_date=date(2026, 1, day),
        currency_code=currency,
        items=[
            {"description": line[0], "unit_price": line[1], "unit_type": (*line, "qty")[2]}
            for line in lines
        ],
        **fields,
    )


async def test_a_duplicate_is_a_fresh_draft_with_the_same_terms(
    db_session, business_profile, client_record
):
    # Defaults that must not leak into the copy.
    client_record.preferred_currency = "GBP"
    client_record.payment_terms_days = 60
    client_record.tax_enabled = 0
    source = await _bill(
        db_session,
        client_record,
        5,
        [("Design", "150.50", "hours"), ("Hosting", 20)],
        currency="EUR",
        payment_terms_days=14,
        due_date=date(2026, 3, 1),
        notes="Thanks",
        client_reference="PO-1",
        show_payment_instructions=False,
        selected_payment_methods='["wire"]',
        tax_enabled=True,
        tax_rate=Decimal("8.875"),
        tax_name="Sales Tax",
        exchange_rate=Decimal("1.1"),
    )
    await InvoiceService.update_invoice(db_session, source.id, status="sent")
    await PaymentService.record_payment(db_session, source.id, source.total)

    copy = await InvoiceService.duplicate_invoice(db_session, source.id, date(2026, 2, 5))

    same = (
        "client_id client_name currency_code notes payment_terms_days show_payment_instructions "
        "selected_payment_methods tax_enabled tax_rate tax_name subtotal tax_amount total "
        "document_type"
    )
    for name in same.split():
        assert getattr(copy, name) == getattr(source, name), name
    assert [(i.description, i.quantity, i.unit_type, i.unit_price) for i in copy.items] == [
        (i.description, i.quantity, i.unit_type, i.unit_price) for i in source.items
    ]
    assert (copy.invoice_number, copy.status, copy.amount_paid) == ("20260205-1", "draft", 0)
    assert (copy.issue_date, copy.due_date) == (date(2026, 2, 5), date(2026, 2, 19))
    assert (copy.client_reference, copy.first_sent_at, copy.paid_at) == (None, None, None)
    # The rate is today's to look up, not the old document's to repeat.
    assert copy.exchange_rate is None
    assert (await db_session.get(Invoice, source.id)).status == "paid"


async def test_a_converted_quote_duplicates_as_an_open_quote(
    db_session, business_profile, client_record
):
    quote = await _bill(db_session, client_record, 1, [("Design", 100)], document_type="quote")
    await InvoiceService.convert_quote_to_invoice(db_session, quote.id)

    copy = await InvoiceService.duplicate_invoice(db_session, quote.id, date(2026, 2, 5))

    assert (copy.document_type, copy.invoice_number) == ("quote", "Q-20260205-1")
    assert copy.converted_to_invoice_id is None
    assert await InvoiceService.convert_quote_to_invoice(db_session, copy.id)


async def test_a_trashed_document_or_client_is_not_duplicated(
    db_session, business_profile, client_record
):
    gone = await _bill(db_session, client_record, 1, [("Design", 100)])
    orphan = await _bill(db_session, client_record, 1, [("Design", 100)])
    await InvoiceService.delete_invoice(db_session, gone.id)
    await ClientService.delete_client(db_session, client_record.id)

    assert await InvoiceService.duplicate_invoice(db_session, gone.id) is None
    with pytest.raises(ValueError, match="Acme Corp is in the trash"):
        await InvoiceService.duplicate_invoice(db_session, orphan.id)


async def test_mcp_duplicates_an_invoice(mcp_db):
    client = await client_tools.create_client(name="Retainer Co")
    source = await invoice_tools.create_invoice(
        client_id=client["id"],
        issue_date="2026-01-31",
        items=[{"description": "Monthly retainer", "unit_price": 2000}],
    )

    copy = await invoice_tools.duplicate_invoice(source["id"], issue_date="2026-02-28")

    assert (copy["invoice_number"], copy["status"], copy["total"]) == (
        "20260228-1",
        "draft",
        "2000.00",
    )
    assert [item["description"] for item in copy["items"]] == ["Monthly retainer"]
    with pytest.raises(ToolError, match="Invoice 999 not found"):
        await invoice_tools.duplicate_invoice(999)
