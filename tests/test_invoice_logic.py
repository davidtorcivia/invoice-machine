"""Tests for invoice numbering, custom numbers, quote conversion, and recurring catch-up."""

from datetime import UTC, date, datetime
from decimal import Decimal

import pytest

from invoice_machine.database import Invoice, RecurringSchedule
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.recurring import RecurringService


def _fixed_now(year, month, day):
    def _now():
        return datetime(year, month, day, 12, 0, tzinfo=UTC)

    return _now


def _items():
    return [{"description": "Work", "quantity": 1, "unit_price": "100"}]


@pytest.mark.asyncio
async def test_auto_number_regenerated_on_date_change(db_session, client_record):
    inv = await InvoiceService.create_invoice(
        db_session, client_id=client_record.id, issue_date=date(2026, 1, 1), items=_items()
    )
    assert inv.invoice_number == "20260101-1"

    updated = await InvoiceService.update_invoice(db_session, inv.id, issue_date=date(2026, 2, 2))
    assert updated.invoice_number == "20260202-1"


@pytest.mark.asyncio
async def test_custom_number_preserved_on_date_change(db_session, client_record):
    inv = await InvoiceService.create_invoice(
        db_session,
        client_id=client_record.id,
        issue_date=date(2026, 1, 1),
        invoice_number_override="INV-ACME-007",
        items=_items(),
    )
    assert inv.invoice_number == "INV-ACME-007"

    updated = await InvoiceService.update_invoice(db_session, inv.id, issue_date=date(2026, 3, 3))
    assert updated.invoice_number == "INV-ACME-007"


@pytest.mark.asyncio
async def test_quote_to_invoice_regenerates_number(db_session, client_record):
    quote = await InvoiceService.create_invoice(
        db_session,
        client_id=client_record.id,
        issue_date=date(2026, 3, 3),
        document_type="quote",
        items=_items(),
    )
    assert quote.invoice_number == "Q-20260303-1"

    updated = await InvoiceService.update_invoice(db_session, quote.id, document_type="invoice")
    assert updated.document_type == "invoice"
    assert updated.invoice_number == "20260303-1"


@pytest.mark.asyncio
async def test_duplicate_override_number_raises(db_session, client_record):
    await InvoiceService.create_invoice(
        db_session, client_id=client_record.id, invoice_number_override="DUP-1", items=_items()
    )
    with pytest.raises(ValueError, match="already exists"):
        await InvoiceService.create_invoice(
            db_session, client_id=client_record.id, invoice_number_override="DUP-1", items=_items()
        )


@pytest.mark.asyncio
async def test_update_kwargs_cannot_set_computed_totals(db_session, client_record):
    """The kwargs allow-list must not let callers overwrite computed money fields."""
    from decimal import Decimal

    inv = await InvoiceService.create_invoice(
        db_session, client_id=client_record.id, items=_items()
    )
    assert inv.total == Decimal("100.00")

    updated = await InvoiceService.update_invoice(db_session, inv.id, total=Decimal("99999.00"))
    assert updated.total == Decimal("100.00")


@pytest.mark.asyncio
async def test_recurring_catches_up_missed_periods(db_session, client_record, monkeypatch):
    """A monthly schedule months overdue generates one invoice per missed period."""
    frozen = _fixed_now(2026, 4, 15)
    monkeypatch.setattr("invoice_machine.service.recurring.utc_now", frozen)
    monkeypatch.setattr("invoice_machine.service.reminders.utc_now", frozen)

    schedule = await RecurringService.create_schedule(
        db_session,
        client_id=client_record.id,
        name="Monthly Retainer",
        frequency="monthly",
        schedule_day=1,
        next_invoice_date=date(2026, 1, 1),
        line_items=[{"description": "Retainer", "quantity": 1, "unit_price": "100"}],
    )

    results = await RecurringService.process_due_schedules(db_session)
    successes = [r for r in results if r.get("success")]

    # Periods 2026-01-01, 02-01, 03-01, 04-01 are due (<= 2026-04-15); 05-01 is not.
    assert len(successes) == 4
    assert sorted(r["issue_date"] for r in successes) == [
        "2026-01-01",
        "2026-02-01",
        "2026-03-01",
        "2026-04-01",
    ]

    await db_session.refresh(schedule)
    assert schedule.next_invoice_date == date(2026, 5, 1)

    # Catching up is idempotent: a second sweep generates nothing.
    again = await RecurringService.process_due_schedules(db_session)
    assert [r for r in again if r.get("success")] == []


@pytest.mark.asyncio
async def test_trigger_consumes_business_due_date_so_sweep_cannot_double_bill(
    db_session, business_profile, client_record, monkeypatch
):
    """Generate-now on the local due morning must advance the schedule."""
    # 23:00 UTC is 08:00 next day in Asia/Tokyo; dating the invoice off UTC today
    # would leave next_invoice_date untouched and let the next sweep bill again.
    frozen = datetime(2026, 8, 17, 23, 0, tzinfo=UTC)

    def _now():
        return frozen

    monkeypatch.setattr("invoice_machine.service.recurring.utc_now", _now)
    monkeypatch.setattr("invoice_machine.service.reminders.utc_now", _now)

    business_profile.business_timezone = "Asia/Tokyo"
    await db_session.commit()

    schedule = await RecurringService.create_schedule(
        db_session,
        client_id=client_record.id,
        name="Tokyo retainer",
        frequency="monthly",
        schedule_day=18,
        next_invoice_date=date(2026, 8, 18),
        line_items=[{"description": "Retainer", "quantity": 1, "unit_price": "100"}],
    )

    result = await RecurringService.trigger_schedule(db_session, schedule.id)
    assert result["success"] is True

    invoice = await InvoiceService.get_invoice(db_session, result["invoice_id"])
    assert invoice.issue_date == date(2026, 8, 18)

    await db_session.refresh(schedule)
    assert schedule.next_invoice_date == date(2026, 9, 18)

    again = await RecurringService.process_due_schedules(db_session)
    assert [r for r in again if r.get("success")] == []


@pytest.mark.asyncio
async def test_unknown_client_is_rejected_without_retrying(db_session, client_record):
    with pytest.raises(ValueError, match="Client 99999 not found"):
        await InvoiceService.create_invoice(db_session, client_id=99999, items=_items())


@pytest.mark.asyncio
async def test_sub_cent_price_is_refused_everywhere_but_a_stored_schedule(
    db_session, client_record
):
    """10,000 words at $0.085 used to be billed as $900 instead of $850."""
    fine = [{"description": "x", "quantity": 10000, "unit_price": "0.085"}]
    with pytest.raises(ValueError, match="2 decimal places"):
        await InvoiceService.create_invoice(db_session, client_id=client_record.id, items=fine)

    inv = await InvoiceService.create_invoice(
        db_session, client_id=client_record.id, items=_items()
    )
    with pytest.raises(ValueError, match="2 decimal places"):
        await InvoiceService.add_item(db_session, inv.id, "x", unit_price="0.085")
    with pytest.raises(ValueError, match="2 decimal places"):
        await InvoiceService.update_item(db_session, inv.items[0].id, unit_price="0.085")

    # Saved before finer prices were refused: refusing now would stop the nightly run.
    schedule = RecurringSchedule(
        client_id=client_record.id,
        name="Old",
        frequency="monthly",
        currency_code="US$",
        next_invoice_date=date(2026, 1, 1),
        line_items='[{"description": "x", "quantity": 3, "unit_price": "12.345"}]',
    )
    db_session.add(schedule)
    await db_session.commit()
    result = await RecurringService.trigger_schedule(db_session, schedule.id)
    assert result["success"], result
    generated = await db_session.get(Invoice, result["invoice_id"])
    assert generated is not None
    assert (generated.items[0].unit_price, generated.total) == (Decimal("12.35"), Decimal("37.05"))
    assert generated.currency_code == "US$"


@pytest.mark.asyncio
async def test_paid_invoice_cannot_become_a_quote(db_session, client_record):
    inv = await InvoiceService.create_invoice(
        db_session, client_id=client_record.id, items=_items()
    )
    await InvoiceService.update_invoice(db_session, inv.id, status="paid")

    with pytest.raises(ValueError, match="document type"):
        await InvoiceService.update_invoice(db_session, inv.id, document_type="quote")


@pytest.mark.asyncio
async def test_sent_quotes_are_never_overdue(db_session, client_record):
    quote = await InvoiceService.create_invoice(
        db_session, client_id=client_record.id, items=_items(), document_type="quote"
    )
    await InvoiceService.update_invoice(db_session, quote.id, status="sent")
    quote.due_date = date(2000, 1, 1)
    await db_session.commit()

    await InvoiceService.update_overdue_invoices(db_session)
    await db_session.refresh(quote)
    assert quote.status == "sent"


@pytest.mark.asyncio
async def test_one_failing_schedule_does_not_abort_the_rest(db_session, client_record, monkeypatch):
    frozen = _fixed_now(2026, 4, 15)
    monkeypatch.setattr("invoice_machine.service.recurring.utc_now", frozen)
    monkeypatch.setattr("invoice_machine.service.reminders.utc_now", frozen)
    items = [{"description": "Retainer", "quantity": 1, "unit_price": "100"}]
    broken = await RecurringService.create_schedule(
        db_session,
        client_id=client_record.id,
        name="Broken",
        frequency="monthly",
        schedule_day=1,
        next_invoice_date=date(2026, 4, 1),
        line_items=items,
    )
    healthy = await RecurringService.create_schedule(
        db_session,
        client_id=client_record.id,
        name="Healthy",
        frequency="monthly",
        schedule_day=1,
        next_invoice_date=date(2026, 4, 1),
        line_items=items,
    )
    original = RecurringService._create_invoice_from_schedule
    broken_id = broken.id

    async def explode_on_broken(session, schedule, period_date):
        if schedule.id == broken_id:
            raise RuntimeError("boom")
        return await original(session, schedule, period_date)

    monkeypatch.setattr(RecurringService, "_create_invoice_from_schedule", explode_on_broken)

    results = await RecurringService.process_due_schedules(db_session)

    by_name = {r["schedule_name"]: r for r in results}
    assert by_name["Broken"]["success"] is False
    assert by_name["Healthy"]["success"] is True
    await db_session.refresh(healthy)
    assert healthy.next_invoice_date == date(2026, 5, 1)
