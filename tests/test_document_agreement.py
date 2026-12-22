"""The client's web page and the PDF describe one document, so they must say the same."""

import html
import re

import pytest

from invoice_machine.service.client_page import render_document
from invoice_machine.service.invoices import InvoiceService

try:
    from invoice_machine.pdf.generator import render_invoice_html
except OSError as e:
    pytest.skip(f"WeasyPrint dependencies missing: {e}", allow_module_level=True)

HOURS = {"description": "Edit", "quantity": "7.5", "unit_type": "hours", "unit_price": "100"}
ONE_HOUR = {**HOURS, "description": "Call", "quantity": 1}
UNITS = {"description": "Logo", "quantity": 3, "unit_price": "100"}


@pytest.fixture
def both(db_session, business_profile, client_record):
    """Create an invoice and return its page and its PDF source, as text."""

    async def _both(items, **fields):
        invoice = await InvoiceService.create_invoice(
            db_session, client_id=client_record.id, items=items, **fields
        )
        page = await render_document(db_session, invoice)
        # The page repeats each quantity inside the description, for narrow screens.
        page = re.sub(r'<div class="breakdown">.*?</div>', "", page)
        return page, render_invoice_html(business_profile, invoice, invoice.items)

    return _both


def _text(markup: str) -> str:
    """The document as read, without styles and tags."""
    body = re.sub(r"(?s)<style.*?</style>|<!--.*?-->", "", markup)
    return " ".join(html.unescape(re.sub(r"<[^>]+>", " ", body)).split())


@pytest.mark.parametrize(
    ("items", "heading", "quantities"),
    [
        ([HOURS], "Hours", ["7.5"]),
        ([UNITS], "Qty", ["3"]),
        ([UNITS, ONE_HOUR, HOURS], "Qty", ["3", "1 hr", "7.5 hrs"]),
    ],
)
@pytest.mark.parametrize("document_type", ["invoice", "quote"])
async def test_the_unit_of_a_quantity(both, items, heading, quantities, document_type):
    for markup in await both(items, document_type=document_type):
        text = _text(markup)
        assert f"Description {heading} Rate Amount" in text
        for item, quantity in zip(items, quantities, strict=True):
            assert f"{item['description']} {quantity} $100.00" in text


@pytest.mark.parametrize(("rate", "printed"), [("10", "10"), ("8.25", "8.25"), ("8.875", "8.875")])
async def test_the_tax_rate(both, rate, printed):
    for markup in await both([UNITS], tax_enabled=1, tax_rate=rate, tax_name="VAT"):
        assert f"VAT ({printed}%)" in _text(markup)


@pytest.mark.parametrize(
    ("notes", "printed"), [(None, "Notes Pay by wire"), ("Thanks", "Notes Thanks"), ("", None)]
)
async def test_removed_notes_do_not_come_back_as_the_default(
    both, db_session, business_profile, notes, printed
):
    business_profile.default_notes = "Pay by wire"
    await db_session.commit()
    for markup in await both([UNITS], notes=notes):
        text = _text(markup)
        if printed:
            assert printed in text
        else:
            assert "Pay by wire" not in text
            assert "Notes" not in text
