"""Rules shared by every surface: rates, prices, currencies and the activity log."""

import re
from datetime import date
from decimal import Decimal
from pathlib import Path

import pytest

from invoice_machine.database import BusinessProfile, Client, Invoice
from invoice_machine.service.common import (
    _ZERO_DECIMAL_CURRENCIES,
    normalize_tax_rate,
    normalize_unit_price,
    resolve_currency,
    round_for_currency,
)
from invoice_machine.service.events import list_events, record_event


@pytest.mark.parametrize(
    ("value", "text"), [("8.875", "8.875"), ("8.25", "8.25"), (0, "0.00"), (8.1, "8.10")]
)
def test_tax_rate_keeps_three_decimals_without_padding(value, text):
    assert str(normalize_tax_rate(value)) == text


@pytest.mark.parametrize("value", ["8.8755", "-1", "100.001", "nan", "abc"])
def test_tax_rate_refuses_what_it_cannot_store(value):
    with pytest.raises(ValueError, match="Tax rate"):
        normalize_tax_rate(value)


async def test_tax_rate_reads_back_as_entered(db_session):
    for number, rate in (("A", "8.875"), ("B", "8.25")):
        db_session.add(
            Invoice(invoice_number=number, issue_date=date(2026, 1, 1), tax_rate=Decimal(rate))
        )
    await db_session.commit()
    db_session.expire_all()
    rows = [await db_session.get(Invoice, i) for i in (1, 2)]
    assert [str(row.tax_rate) for row in rows] == ["8.875", "8.25"]


def test_sub_cent_price_is_refused_not_rounded():
    assert normalize_unit_price("12.340") == Decimal("12.34")
    with pytest.raises(ValueError, match="2 decimal places"):
        normalize_unit_price("0.085")


def test_currency_comes_from_the_client_then_the_business():
    client = Client(preferred_currency="eur")
    business = BusinessProfile(default_currency_code="GBP")
    assert resolve_currency("usd", client, business) == "USD"
    assert resolve_currency(None, client, business) == "EUR"
    assert resolve_currency("", Client(preferred_currency=""), business) == "GBP"
    assert resolve_currency(None) == "USD"
    with pytest.raises(ValueError, match="3-letter"):
        resolve_currency("US Dollars")


def test_rounding_follows_what_the_currency_can_express():
    assert round_for_currency("81.42", "JPY") == Decimal("81.00")
    assert round_for_currency("81.425", "USD") == Decimal("81.43")
    # Money is stored at two places, so three-decimal currencies stop there too.
    assert round_for_currency("1.2345", "KWD") == Decimal("1.23")


async def test_recording_an_event_does_not_make_the_pdf_stale(db_session):
    invoice = Invoice(invoice_number="A", issue_date=date(2026, 1, 1))
    db_session.add(invoice)
    await db_session.commit()
    await db_session.refresh(invoice)
    before = invoice.updated_at

    await record_event(db_session, invoice.id, "emailed", recipient="a@b.test", subject=None)
    await db_session.commit()
    await db_session.refresh(invoice)

    assert invoice.updated_at == before
    [event] = await list_events(db_session, invoice.id)
    assert (event["type"], event["detail"]) == ("emailed", {"recipient": "a@b.test"})


def test_the_browser_rounds_the_same_currencies_as_the_server():
    """The form previews totals the server will compute, so the two lists must match."""
    stores = Path(__file__).parents[1] / "frontend" / "src" / "lib" / "stores.js"
    listed = re.search(r"ZERO_DECIMAL_CURRENCIES = new Set\(\s*'([A-Z ]+)'", stores.read_text())
    assert listed and set(listed[1].split()) == _ZERO_DECIMAL_CURRENCIES
