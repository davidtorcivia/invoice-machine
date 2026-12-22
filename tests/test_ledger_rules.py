"""What an invoice's money, dates and history do when something about it changes."""

import asyncio
import csv
import io
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import select

from invoice_machine.database import Payment
from invoice_machine.service import analytics, invoices
from invoice_machine.service.clients import ClientService
from invoice_machine.service.events import list_events
from invoice_machine.service.export import export_csv_text
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.payments import PaymentService
from invoice_machine.service.profile import BusinessProfileUpdate, apply_profile_updates


def _freeze(monkeypatch, *when):
    """Pin the clock that every business date comes from."""
    moment = datetime(*when, tzinfo=UTC)
    monkeypatch.setattr("invoice_machine.service.reminders.utc_now", lambda: moment)


async def _sent(session, *prices, **kwargs):
    invoice = await InvoiceService.create_invoice(
        session,
        items=[
            {"description": f"Line {i}", "quantity": 1, "unit_price": price}
            for i, price in enumerate(prices)
        ],
        **kwargs,
    )
    return await InvoiceService.update_invoice(session, invoice.id, status="sent")


async def _payments(session, invoice_id):
    rows = await session.execute(
        select(Payment.amount, Payment.payment_date, Payment.method).where(
            Payment.invoice_id == invoice_id
        )
    )
    return [tuple(row) for row in rows]


def _lines(invoice):
    return [
        {"id": item.id, "description": item.description, "unit_price": item.unit_price}
        for item in invoice.items
    ]


async def _event_types(session, invoice_id):
    return [event["type"] for event in reversed(await list_events(session, invoice_id))]


# --- Tax rates -------------------------------------------------------------------------


async def test_a_typo_fix_does_not_reopen_an_invoice_taxed_at_three_decimals(db_session):
    invoice = await _sent(db_session, 10000, tax_enabled=True, tax_rate=Decimal("8.875"))
    await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    # The rate as stored, not the one still in memory from creating it.
    await db_session.refresh(invoice)

    await InvoiceService.update_item(db_session, invoice.items[0].id, description="Fixed")

    assert (invoice.status, invoice.total) == ("paid", Decimal("10887.50"))


async def test_every_write_path_refuses_a_rate_it_cannot_store(db_session, business_profile):
    fine = Decimal("8.8755")
    invoice = await _sent(db_session, 100)
    client = await ClientService.create_client(db_session, name="A", tax_rate=Decimal("8.875"))
    assert str(client.tax_rate) == "8.875"

    for attempt in (
        lambda: InvoiceService.create_invoice(db_session, tax_rate=fine),
        lambda: InvoiceService.update_invoice(db_session, invoice.id, tax_rate=fine),
        lambda: ClientService.create_client(db_session, name="B", tax_rate=fine),
        lambda: ClientService.update_client(db_session, client.id, tax_rate=fine),
    ):
        with pytest.raises(ValueError, match="3 decimal places"):
            await attempt()
    with pytest.raises(ValueError, match="3 decimal places"):
        BusinessProfileUpdate(default_tax_rate=fine)


# --- Reports ---------------------------------------------------------------------------


async def test_paid_and_received_mean_the_same_thing_everywhere(
    db_session, business_profile, client_record, monkeypatch
):
    """The ledger-2 case: a part payment was in one Paid figure and not in the other."""
    _freeze(monkeypatch, 2026, 6, 15, 12)
    kwargs = {"client_id": client_record.id}
    a = await _sent(db_session, 1000, issue_date=date(2025, 12, 1), **kwargs)
    b = await _sent(db_session, 2000, issue_date=date(2026, 2, 1), **kwargs)
    c = await _sent(db_session, 500, issue_date=date(2026, 5, 1), **kwargs)
    for invoice, amount, day in (
        (a, 1000, date(2026, 1, 10)),
        (b, 1500, date(2026, 3, 1)),
        (c, 200, date(2026, 5, 30)),
        (c, 300, date(2026, 6, 10)),
    ):
        await PaymentService.record_payment(db_session, invoice.id, amount, day)

    year = (date(2026, 1, 1), date(2026, 12, 31))
    revenue = await analytics.revenue_summary(db_session, *year)
    consolidated = await analytics.consolidated_summary(db_session, *year)
    assert revenue["totals"]["paid"] == consolidated["paid"] == "2000.00"
    assert revenue["totals"]["received"] == "3000.00"

    # January has a payment and no invoices, and still gets a row.
    by_period = {row["period"]: row for row in revenue["breakdown"]}
    assert list(by_period) == sorted(by_period)
    assert by_period["2026-01"]["received"] == "1000.00"
    assert (by_period["2026-01"]["invoiced"], by_period["2026-01"]["count"]) == ("0.00", 0)
    assert (by_period["2026-05"]["paid"], by_period["2026-05"]["received"]) == ("500.00", "200.00")

    assert (await analytics.dashboard_summary(db_session))["paid_this_month"] == "300.00"

    [stats] = await analytics.client_lifetime_values(db_session, client_id=client_record.id)
    assert (stats["total_paid"], stats["total_outstanding"]) == ("3000.00", "500.00")
    assert stats["paid_invoice_count"] == 2


async def test_client_outstanding_covers_every_currency(db_session, client_record):
    await _sent(db_session, 100, client_id=client_record.id, currency_code="USD")
    await _sent(db_session, 900, client_id=client_record.id, currency_code="EUR")
    draft = await _sent(db_session, 5, client_id=client_record.id, currency_code="EUR")
    await InvoiceService.update_invoice(db_session, draft.id, status="cancelled")

    [stats] = await analytics.client_lifetime_values(db_session, client_id=client_record.id)
    owed = {code: entry["outstanding"] for code, entry in stats["by_currency"].items()}
    assert owed == {"USD": "100.00", "EUR": "900.00"}


async def test_payments_on_cancelled_or_trashed_invoices_are_not_income(
    db_session, business_profile
):
    for change in ("cancelled", "deleted"):
        invoice = await _sent(db_session, 100)
        await PaymentService.record_payment(db_session, invoice.id, 40)
        if change == "cancelled":
            await InvoiceService.update_invoice(db_session, invoice.id, status="cancelled")
        else:
            await InvoiceService.delete_invoice(db_session, invoice.id)

    assert (await analytics.dashboard_summary(db_session))["paid_this_month"] == "0.00"
    assert (await analytics.revenue_summary(db_session))["totals"]["received"] == "0.00"


async def test_amount_due_column_adds_up_to_receivables(db_session, business_profile):
    await _sent(db_session, 500)
    cancelled = await _sent(db_session, 900)
    await InvoiceService.update_invoice(db_session, cancelled.id, status="cancelled")
    await _sent(db_session, 5000, document_type="quote")

    text = (await export_csv_text(db_session, "invoices")).lstrip("\ufeff")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert sorted(row["amount_due"] for row in rows) == ["0.00", "0.00", "500.00"]
    assert sorted(row["total"] for row in rows) == ["500.00", "5000.00", "900.00"]


# --- The business date -----------------------------------------------------------------


async def test_new_years_eve_stays_in_the_old_year(db_session, business_profile, monkeypatch):
    """8pm on Dec 31 in New York is already Jan 1 in UTC."""
    business_profile.business_timezone = "America/New_York"
    await db_session.commit()
    _freeze(monkeypatch, 2027, 1, 1, 1)
    eve = date(2026, 12, 31)

    marked = await _sent(db_session, 5000, due_date=eve)
    assert marked.issue_date == eve
    assert marked.invoice_number == "20261231-1"
    aging = await PaymentService.aging_report(db_session)
    assert aging["as_of"] == "2026-12-31"
    assert aging["invoices"][0]["days_overdue"] == 0

    marked = await InvoiceService.update_invoice(db_session, marked.id, status="paid")
    assert await _payments(db_session, marked.id) == [(Decimal("5000.00"), eve, "system_mark_paid")]
    assert marked.paid_at is not None and marked.paid_at.date() == eve

    recorded = await _sent(db_session, 10)
    payment = await PaymentService.record_payment(db_session, recorded.id, 10)
    assert payment is not None and payment.payment_date == eve

    quote = await _sent(db_session, 1, document_type="quote")
    invoice = await InvoiceService.convert_quote_to_invoice(db_session, quote.id)
    assert invoice is not None and invoice.issue_date == eve

    assert (await analytics.dashboard_summary(db_session))["paid_this_month"] == "5010.00"
    summary = await analytics.revenue_summary(db_session)
    assert summary["period"] == "2026-01-01 to 2026-12-31"
    assert summary["totals"]["overdue"] == "0.00"


async def test_filters_agree_with_is_overdue_before_the_sweep_runs(
    db_session, business_profile, monkeypatch
):
    from invoice_machine.presenters import serialize_invoice

    _freeze(monkeypatch, 2026, 6, 15, 12)
    today = date(2026, 6, 15)
    yesterday = today - timedelta(days=1)
    late = await _sent(db_session, 10, due_date=yesterday)
    due_today = await _sent(db_session, 10, due_date=today)
    quote = await _sent(db_session, 10, due_date=yesterday, document_type="quote")
    no_due_date = await _sent(db_session, 10)
    no_due_date.due_date = None
    await db_session.commit()

    async def listed(status):
        rows = await InvoiceService.list_invoices(db_session, status=status)
        page, total = await InvoiceService.list_invoices_paginated(db_session, status=status)
        assert (len(page), total) == (len(rows), len(rows))
        for row in rows:
            assert serialize_invoice(row, today=today)["is_overdue"] == (status == "overdue")
        return {row.id for row in rows}

    async def check():
        assert await listed("overdue") == {late.id}
        assert await listed("sent") == {due_today.id, quote.id, no_due_date.id}

    await check()
    assert await InvoiceService.update_overdue_invoices(db_session) == 1
    db_session.expire_all()
    await check()


# --- Marking paid ----------------------------------------------------------------------


async def test_overlapping_mark_paid_requests_record_one_payment(session_maker):
    async with session_maker() as session:
        invoice_id = (await _sent(session, 1000)).id

    async def mark_paid():
        async with session_maker() as session:
            await InvoiceService.update_invoice(session, invoice_id, status="paid")

    async def bulk():
        async with session_maker() as session:
            await InvoiceService.bulk_action(session, "mark_paid", [invoice_id])

    await asyncio.gather(mark_paid(), mark_paid(), bulk())

    async with session_maker() as session:
        invoice = await InvoiceService.get_invoice(session, invoice_id)
        assert (invoice.status, invoice.amount_paid) == ("paid", Decimal("1000.00"))
        assert len(await _payments(session, invoice_id)) == 1
        assert (await _event_types(session, invoice_id)).count("payment_recorded") == 1


async def test_marking_paid_keeps_other_edits_in_the_same_request(db_session):
    invoice = await _sent(db_session, 100)
    updated = await InvoiceService.update_invoice(
        db_session, invoice.id, status="paid", client_reference="PO-1", notes="Thanks"
    )
    assert (updated.status, updated.client_reference, updated.notes) == ("paid", "PO-1", "Thanks")


async def test_paid_at_follows_the_payments(db_session):
    paid_on = date(2026, 11, 20)
    invoice = await _sent(db_session, 1000)
    payment = await PaymentService.record_payment(db_session, invoice.id, 1000, date(2026, 12, 20))

    await PaymentService.update_payment(db_session, payment.id, payment_date=paid_on)
    assert invoice.paid_at.date() == paid_on

    reverted = await InvoiceService.update_invoice(db_session, invoice.id, status="sent")
    assert (reverted.status, reverted.paid_at) == ("sent", None)
    again = await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    assert again.paid_at.date() == paid_on
    assert len(await _payments(db_session, invoice.id)) == 1


async def test_a_zero_total_invoice_can_be_marked_paid(db_session):
    invoice = await _sent(db_session, 0)
    updated = await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    assert updated.status == "paid"
    assert updated.paid_at is not None
    assert await _payments(db_session, invoice.id) == []


# --- Due dates and reminders -----------------------------------------------------------


@pytest.mark.parametrize(
    ("new_due", "kept"),
    [
        (date(2026, 7, 31), []),  # renegotiated: a fresh schedule
        (date(2026, 6, 16), [-3]),  # tomorrow: the -3 day nudge must not fire at once
        (date(2026, 6, 1), [-3, 1, 7, 14]),  # the UI resends an unchanged date on every save
    ],
)
async def test_moving_the_due_date_restarts_reminders(db_session, monkeypatch, new_due, kept):
    _freeze(monkeypatch, 2026, 6, 15, 12)
    invoice = await _sent(db_session, 100, issue_date=date(2026, 5, 1), due_date=date(2026, 6, 1))
    invoice.reminders_sent = "[-3, 1, 7, 14]"
    await db_session.commit()

    updated = await InvoiceService.update_invoice(db_session, invoice.id, due_date=new_due)
    assert updated.reminders_sent_list == kept


async def test_an_agreed_due_date_survives_an_issue_date_change(db_session):
    agreed = date(2027, 3, 31)
    invoice = await _sent(db_session, 1, issue_date=date(2027, 1, 1), due_date=agreed)

    async def move(issue, **kwargs):
        moved = await InvoiceService.update_invoice(
            db_session, invoice.id, issue_date=issue, **kwargs
        )
        return moved.due_date

    assert await move(date(2027, 1, 2)) == agreed
    # Never due before it was issued.
    assert await move(date(2027, 4, 1)) == date(2027, 5, 1)
    # Now derived from the terms, so it moves along.
    assert await move(date(2027, 4, 2)) == date(2027, 5, 2)
    assert await move(date(2027, 4, 3), payment_terms_days=10) == date(2027, 4, 13)


# --- Currencies ------------------------------------------------------------------------


async def test_an_omitted_currency_is_the_clients_then_the_business(db_session, business_profile):
    business_profile.default_currency_code = "GBP"
    client = await ClientService.create_client(db_session, name="A", preferred_currency="eur")
    assert client.preferred_currency == "EUR"

    async def currency(**kwargs):
        invoice = await InvoiceService.create_invoice(db_session, **kwargs)
        return invoice.currency_code, invoice.exchange_rate

    assert await currency(client_id=client.id) == ("EUR", None)
    assert await currency() == ("GBP", 1)
    assert (await currency(client_id=client.id, currency_code="usd"))[0] == "USD"
    with pytest.raises(ValueError, match="3-letter"):
        await currency(currency_code="US Dollars")
    with pytest.raises(ValueError, match="3-letter"):
        await ClientService.update_client(db_session, client.id, preferred_currency="ZZ")
    cleared = await ClientService.update_client(db_session, client.id, preferred_currency="")
    assert cleared.preferred_currency is None


async def test_yen_amounts_are_whole_yen(db_session):
    invoice = await _sent(
        db_session, "999", "0.50", currency_code="JPY", tax_enabled=True, tax_rate=Decimal("8.25")
    )
    assert [item.total for item in invoice.items] == [999, 1]
    assert (invoice.subtotal, invoice.tax_amount, invoice.total) == (1000, 83, 1083)

    item = await InvoiceService.update_item(db_session, invoice.items[1].id, unit_price="1.50")
    assert item.total == 2
    item = await InvoiceService.add_item(db_session, invoice.id, "x", 1, "2.50")
    assert item.total == 3


async def test_a_changed_default_currency_does_not_relabel_old_rates(db_session, business_profile):
    business_profile.fx_rates = '{"EUR": "1.10", "GBP": "1.27"}'
    await db_session.commit()
    dollars = await _sent(db_session, 1000, currency_code="USD")
    await _sent(db_session, 1000, currency_code="EUR")
    quote = await _sent(db_session, 10, currency_code="GBP", document_type="quote")
    before = await analytics.consolidated_summary(db_session)
    assert (before["invoiced"], before["coverage"]["complete"]) == ("2100.00", True)

    apply_profile_updates(business_profile, {"default_currency_code": "EUR"})
    await db_session.commit()
    after = await analytics.consolidated_summary(db_session)
    assert (after["currency"], after["invoiced"]) == ("EUR", "1000.00")
    assert after["coverage"]["uncovered_by_currency"] == {"USD": 1}

    # The saved rates and the quote's own rate pointed at dollars.
    converted = await InvoiceService.convert_quote_to_invoice(db_session, quote.id)
    assert (converted.exchange_rate, converted.base_currency_code) == (None, "EUR")

    # Entering a rate now is a rate into euros, which covers the invoice again.
    await InvoiceService.update_invoice(db_session, dollars.id, exchange_rate=Decimal("0.9"))
    fixed = await analytics.consolidated_summary(db_session, date(2020, 1, 1))
    assert fixed["invoiced"] == "1900.00"


async def test_saving_the_same_default_currency_keeps_the_rates(business_profile):
    business_profile.fx_rates = '{"EUR": "1.10"}'
    apply_profile_updates(business_profile, {"default_currency_code": "USD"})
    assert business_profile.fx_rates is not None


# --- Input that used to crash ----------------------------------------------------------


async def test_unusable_input_is_explained(db_session):
    invoice_id = (await _sent(db_session, 1)).id
    for attempt, message in (
        (lambda: InvoiceService.create_invoice(db_session, client_id=0), "Client 0 not found"),
        (lambda: _sent(db_session, "1e30"), "too large"),
        (lambda: InvoiceService.add_item(db_session, invoice_id, "x", 1, "1e30"), "too large"),
        (
            lambda: InvoiceService.update_invoice(
                db_session, invoice_id, issue_date=date(9999, 12, 31)
            ),
            "too far in the future",
        ),
    ):
        with pytest.raises(ValueError, match=message):
            await attempt()
        await db_session.rollback()

    # Ordinary for rupiah and dong.
    big = await _sent(db_session, 250_000_000, currency_code="IDR")
    assert big.total == 250_000_000


# --- Replacing the line items ----------------------------------------------------------


async def test_items_replace_the_whole_list(db_session):
    invoice = await _sent(db_session, 600, 400)
    keep = _lines(invoice)[1]

    updated = await InvoiceService.update_invoice(
        db_session,
        invoice.id,
        notes="Revised",
        items=[
            {"description": "New", "quantity": 2, "unit_price": 50, "unit_type": "hours"},
            {**keep, "unit_price": "450"},
        ],
    )

    assert [(i.description, i.total, i.unit_type) for i in updated.items] == [
        ("New", Decimal("100.00"), "hours"),
        ("Line 1", Decimal("450.00"), "qty"),
    ]
    assert updated.items[1].id == keep["id"]
    assert (updated.total, updated.notes) == (Decimal("550.00"), "Revised")

    emptied = await InvoiceService.update_invoice(db_session, invoice.id, items=[])
    assert (emptied.items, emptied.total) == ([], 0)


async def test_a_refused_item_list_changes_nothing(db_session):
    invoice = await _sent(db_session, 100)
    other = await _sent(db_session, 5)
    invoice_id, mine, theirs = invoice.id, _lines(invoice)[0], _lines(other)[0]

    for items, message in (
        ([{"description": "x", "unit_price": 1}, theirs], "not on this invoice"),
        ([mine, mine], "listed twice"),
        ([{**mine, "unit_price": "0.085"}], "2 decimal places"),
    ):
        with pytest.raises(ValueError, match=message):
            await InvoiceService.update_invoice(db_session, invoice_id, notes="x", items=items)
        await db_session.rollback()

    unchanged = await InvoiceService.get_invoice(db_session, invoice_id)
    await db_session.refresh(unchanged)
    assert (unchanged.total, unchanged.notes, len(unchanged.items)) == (100, None, 1)


async def test_an_omitted_unit_type_keeps_the_stored_one(db_session):
    invoice = await InvoiceService.create_invoice(
        db_session,
        items=[{"description": "x", "quantity": 2, "unit_price": 9, "unit_type": "hours"}],
    )
    updated = await InvoiceService.update_invoice(
        db_session, invoice.id, items=[{"id": invoice.items[0].id, "description": "y"}]
    )
    [item] = updated.items
    assert (item.description, item.unit_type, item.total) == ("y", "hours", 18)


async def test_lowering_a_marked_paid_invoice_lowers_its_placeholder(db_session):
    invoice = await _sent(db_session, 600, 400)
    invoice = await InvoiceService.update_invoice(db_session, invoice.id, status="paid")

    # Same total in different proportions: must not pass through a lower one.
    first, second = _lines(invoice)
    swapped = [{**first, "unit_price": 400}, {**second, "unit_price": 600}]
    invoice = await InvoiceService.update_invoice(db_session, invoice.id, items=swapped)
    assert (invoice.status, invoice.total, invoice.amount_paid) == ("paid", 1000, 1000)

    lowered = [{**first, "unit_price": 400}, {**second, "unit_price": 400}]
    invoice = await InvoiceService.update_invoice(db_session, invoice.id, items=lowered)
    assert (invoice.status, invoice.total, invoice.amount_paid) == ("paid", 800, 800)

    # Raising it is new money owed, as it was before.
    invoice = await InvoiceService.update_invoice(db_session, invoice.id, items=swapped)
    assert (invoice.status, invoice.amount_due) == ("sent", 200)


async def test_lowering_the_total_never_touches_real_payments(db_session):
    invoice = await _sent(db_session, 1000)
    await PaymentService.record_payment(db_session, invoice.id, 700, method="check")
    invoice = await InvoiceService.update_invoice(db_session, invoice.id, status="paid")

    [line] = _lines(invoice)
    invoice = await InvoiceService.update_invoice(
        db_session, invoice.id, items=[{**line, "unit_price": 500}]
    )
    assert (invoice.status, invoice.amount_paid) == ("paid", 700)
    assert [(amount, method) for amount, _, method in await _payments(db_session, invoice.id)] == [
        (700, "check")
    ]


async def test_paid_and_items_together_settle_the_new_total(db_session):
    invoice = await _sent(db_session, 100)
    [line] = _lines(invoice)
    paid = await InvoiceService.update_invoice(
        db_session, invoice.id, status="paid", items=[{**line, "unit_price": 150}]
    )
    assert (paid.status, paid.total, paid.amount_paid) == ("paid", 150, 150)


async def _stripe(session, invoice_id, amount, day=date(2026, 6, 10), external_id="cs_1"):
    return await PaymentService.record_payment(
        session,
        invoice_id,
        amount,
        day,
        method="stripe",
        provider="stripe",
        external_id=external_id,
        allow_overpayment=True,
    )


async def test_a_late_stripe_payment_replaces_the_mark_paid_placeholder(
    db_session, business_profile, monkeypatch
):
    """The owner saw the money in Stripe and marked it paid before the webhook landed."""
    _freeze(monkeypatch, 2026, 6, 15, 12)
    invoice = await _sent(db_session, 1000)
    await PaymentService.record_payment(
        db_session, invoice.id, 300, date(2026, 6, 1), method="check"
    )
    await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    await _stripe(db_session, invoice.id, 700)

    assert await _payments(db_session, invoice.id) == [
        (300, date(2026, 6, 1), "check"),
        (700, date(2026, 6, 10), "stripe"),
    ]
    await db_session.refresh(invoice)
    assert (invoice.status, invoice.amount_paid) == ("paid", 1000)
    # The day the money came in, not the day someone clicked.
    assert invoice.paid_at.date() == date(2026, 6, 10)
    june = await analytics.revenue_summary(db_session, date(2026, 6, 1), date(2026, 6, 30))
    assert june["totals"]["received"] == "1000.00"

    # If the client did pay twice, this is where the owner can see it.
    newest, stripe, *_ = await list_events(db_session, invoice.id)
    assert (stripe["type"], stripe["detail"]["method"]) == ("payment_recorded", "stripe")
    assert newest["type"] == "payment_deleted"
    assert newest["detail"] == {
        "amount": "700.00",
        "currency_code": "USD",
        "payment_date": "2026-06-15",
        "method": "system_mark_paid",
    }


async def test_a_placeholder_cut_in_part_is_recorded(db_session):
    invoice = await _sent(db_session, 100)
    await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    await _stripe(db_session, invoice.id, 40)

    rows = {method: amount for amount, _, method in await _payments(db_session, invoice.id)}
    assert rows == {"system_mark_paid": 60, "stripe": 40}
    [newest, *_] = await list_events(db_session, invoice.id)
    assert newest["type"] == "payment_deleted"
    assert (newest["detail"]["amount"], newest["detail"]["remaining"]) == ("40.00", "60.00")


async def test_paying_online_twice_is_still_an_overpayment(db_session):
    invoice = await _sent(db_session, 100)
    await _stripe(db_session, invoice.id, 100)
    await _stripe(db_session, invoice.id, 100, external_id="cs_2")
    await db_session.refresh(invoice)
    assert invoice.amount_paid == 200


@pytest.mark.parametrize("change", ["cancelled", "trashed"])
async def test_a_payment_already_recorded_is_not_refused_later(db_session, change):
    """Stripe's two events for one checkout can arrive around a cancellation."""
    invoice = await _sent(db_session, 100)
    first = await _stripe(db_session, invoice.id, 100)
    if change == "cancelled":
        await InvoiceService.update_invoice(db_session, invoice.id, status="cancelled")
    else:
        await InvoiceService.delete_invoice(db_session, invoice.id)
    assert (await _stripe(db_session, invoice.id, 100)).id == first.id


async def test_taking_the_tax_off_lowers_a_mark_paid_placeholder(db_session):
    """No line changes, so an assistant sends no items."""
    invoice = await _sent(db_session, 1000, tax_enabled=1, tax_rate=Decimal("8.875"))
    await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    invoice = await InvoiceService.update_invoice(db_session, invoice.id, tax_enabled=0)
    assert (invoice.status, invoice.total, invoice.amount_paid) == ("paid", 1000, 1000)


@pytest.mark.parametrize("how", ["items", "add_item"])
async def test_lines_added_after_marking_an_empty_invoice_paid_are_owed(db_session, how):
    invoice = await _sent(db_session)
    invoice = await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    assert (invoice.status, invoice.total) == ("paid", 0)

    line = {"description": "Work", "quantity": 1, "unit_price": 500}
    if how == "items":
        await InvoiceService.update_invoice(db_session, invoice.id, items=[line])
    else:
        await InvoiceService.add_item(db_session, invoice.id, **line)

    await db_session.refresh(invoice)
    assert (invoice.status, invoice.amount_due, invoice.paid_at) == ("sent", 500, None)
    assert (await analytics.dashboard_summary(db_session))["total_outstanding"] == "500.00"


async def test_an_online_payment_takes_the_invoice_out_of_draft(
    db_session, business_profile, monkeypatch
):
    """Its page stays open after "Back to Draft", so the client can still pay."""
    _freeze(monkeypatch, 2026, 6, 15, 12)
    invoice = await _sent(db_session, 100)
    await InvoiceService.update_invoice(db_session, invoice.id, status="draft")
    await _stripe(db_session, invoice.id, 100)

    await db_session.refresh(invoice)
    assert (invoice.status, invoice.paid_at.date()) == ("paid", date(2026, 6, 10))
    assert (await analytics.dashboard_summary(db_session))["paid_this_month"] == "100.00"
    changes = [
        e["detail"] for e in await list_events(db_session, invoice.id) if "to" in e["detail"]
    ]
    assert changes[0] == {"from": "draft", "to": "sent"}


async def test_a_payment_typed_in_leaves_a_draft_a_draft(db_session):
    invoice = await _sent(db_session, 100)
    await InvoiceService.update_invoice(db_session, invoice.id, status="draft")
    await PaymentService.record_payment(db_session, invoice.id, 100)
    await db_session.refresh(invoice)
    assert invoice.status == "draft"


async def test_a_payment_sees_a_total_raised_since_the_invoice_was_read(session_maker):
    async with session_maker() as paying, session_maker() as editing:
        invoice = await _sent(paying, 100)
        await InvoiceService.add_item(editing, invoice.id, "Extra", unit_price=50)
        await _stripe(paying, invoice.id, 100)

    async with session_maker() as session:
        invoice = await InvoiceService.get_invoice(session, invoice.id)
        assert (invoice.status, invoice.amount_due) == ("sent", 50)


@pytest.mark.parametrize(
    ("edit", "expected"),
    [("add", ("sent", 50)), ("update", ("sent", 50)), ("remove", ("paid", 0))],
)
async def test_an_item_edit_sees_a_payment_made_since_the_invoice_was_read(
    session_maker, edit, expected
):
    async with session_maker() as editing, session_maker() as paying:
        prices = (100, 50) if edit == "remove" else (100,)
        invoice = await _sent(editing, *prices)
        item_id = invoice.items[-1].id
        await _stripe(paying, invoice.id, 100)
        if edit == "add":
            await InvoiceService.add_item(editing, invoice.id, "Extra", unit_price=50)
        elif edit == "update":
            await InvoiceService.update_item(editing, item_id, unit_price=150)
        else:
            await InvoiceService.remove_item(editing, item_id)

    async with session_maker() as session:
        invoice = await InvoiceService.get_invoice(session, invoice.id)
        assert (invoice.status, invoice.amount_due) == expected


async def test_correcting_a_payment_sees_a_total_raised_since_it_was_read(session_maker):
    async with session_maker() as paying, session_maker() as editing:
        invoice = await _sent(paying, 100)
        payment = await PaymentService.record_payment(paying, invoice.id, 50)
        await InvoiceService.add_item(editing, invoice.id, "Extra", unit_price=50)
        await PaymentService.update_payment(paying, payment.id, amount=100)

    async with session_maker() as session:
        invoice = await InvoiceService.get_invoice(session, invoice.id)
        assert (invoice.status, invoice.amount_due) == ("sent", 50)


async def test_correcting_a_payment_deleted_since_it_was_read(session_maker):
    """The webhook deletes a mark-paid row when the real payment arrives."""
    async with session_maker() as correcting, session_maker() as other:
        invoice = await _sent(correcting, 100)
        payment = await PaymentService.record_payment(correcting, invoice.id, 100)
        await PaymentService.delete_payment(other, payment.id)
        assert await PaymentService.update_payment(correcting, payment.id, amount=60) is None


async def test_a_payment_retried_alongside_itself_is_recorded_once(session_maker):
    """Both calls wait for the same lock; the second must find the payment, not a refusal."""
    async with session_maker() as session:
        invoice_id = (await _sent(session, 100)).id

    async def pay():
        async with session_maker() as session:
            payment = await PaymentService.record_payment(
                session, invoice_id, 100, idempotency_key="once"
            )
            return payment.id

    first, second = await asyncio.gather(pay(), pay())
    assert first == second


# --- History ---------------------------------------------------------------------------


async def test_history_records_what_happened(db_session, monkeypatch):
    _freeze(monkeypatch, 2026, 6, 15, 12)
    invoice = await _sent(db_session, 100, due_date=date(2026, 6, 14), issue_date=date(2026, 6, 1))
    await InvoiceService.update_overdue_invoices(db_session)
    payment = await PaymentService.record_payment(
        db_session, invoice.id, 40, date(2026, 6, 2), method="check"
    )
    await PaymentService.delete_payment(db_session, payment.id)
    # A save that leaves the status alone is not a status change.
    await InvoiceService.update_invoice(db_session, invoice.id, status="overdue", notes="n")

    events = list(reversed(await list_events(db_session, invoice.id)))
    money = {
        "amount": "40.00",
        "currency_code": "USD",
        "payment_date": "2026-06-02",
        "method": "check",
    }
    assert [(event["type"], event["detail"]) for event in events] == [
        ("created", {}),
        ("status_changed", {"from": "draft", "to": "sent"}),
        ("status_changed", {"from": "sent", "to": "overdue"}),
        ("payment_recorded", money),
        ("payment_deleted", money),
    ]


async def test_converting_is_recorded_on_the_quote(db_session):
    quote = await _sent(db_session, 100, document_type="quote")
    invoice = await InvoiceService.convert_quote_to_invoice(db_session, quote.id)

    [newest, *_] = await list_events(db_session, quote.id)
    assert newest["type"] == "converted"
    assert newest["detail"] == {
        "invoice_id": invoice.id,
        "invoice_number": invoice.invoice_number,
    }
    assert await _event_types(db_session, invoice.id) == ["created"]


async def test_converting_survives_a_number_taken_at_the_same_moment(db_session, monkeypatch):
    """The retry rolls back, which expires the quote the history entry is about."""
    quote = await _sent(db_session, 100, document_type="quote")
    quote_id = quote.id
    taken = (await _sent(db_session, 5)).invoice_number
    real = invoices.generate_invoice_number
    numbers = iter([taken])

    async def generate(*args):
        return next(numbers, None) or await real(*args)

    monkeypatch.setattr(invoices, "generate_invoice_number", generate)
    invoice = await InvoiceService.convert_quote_to_invoice(db_session, quote_id)

    assert invoice.invoice_number != taken
    [newest, *_] = await list_events(db_session, quote_id)
    assert (newest["type"], newest["detail"]["invoice_id"]) == ("converted", invoice.id)


async def test_undoing_mark_paid_is_recorded(db_session):
    invoice = await _sent(db_session, 100)
    await InvoiceService.update_invoice(db_session, invoice.id, status="paid")
    await InvoiceService.update_invoice(db_session, invoice.id, status="sent")
    assert (await _event_types(db_session, invoice.id))[2:] == [
        "payment_recorded",
        "status_changed",
        "payment_deleted",
        "status_changed",
    ]
