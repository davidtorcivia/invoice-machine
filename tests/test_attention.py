"""The dashboard's "Needs attention" list: what gets on it, why, and in what order."""

import smtplib
from datetime import date, datetime, timedelta
from decimal import Decimal

import pytest
from sqlalchemy import event, update

from invoice_machine.database import BusinessProfile, Client, Invoice, InvoiceEvent
from invoice_machine.service.attention import needs_attention
from invoice_machine.service.events import (
    EMAIL_FAILED,
    EMAILED,
    LINK_OPENED,
    PAYMENT_UNRECORDED,
    REMINDER_SENT,
    record_event,
    record_unrecorded_payment,
)
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.payments import PaymentService
from invoice_machine.service.recurring import RecurringService
from invoice_machine.utils import utc_now

TODAY = utc_now().date()


def days_ago(days: float) -> datetime:
    return utc_now() - timedelta(days=days)


@pytest.fixture(autouse=True)
async def acme(db_session, business_profile):
    client = Client(name="Dana Reyes", business_name="Acme Corp", email="ap@acme.example")
    db_session.add(client)
    await db_session.commit()
    return client


@pytest.fixture
def make(db_session, acme):
    """Create a document, then set the columns a test needs directly."""

    async def _make(status="sent", *, price="100.00", client=acme, **columns) -> Invoice:
        invoice = await InvoiceService.create_invoice(
            db_session,
            client_id=client.id if client else None,
            document_type=columns.pop("document_type", "invoice"),
            currency_code=columns.pop("currency_code", "USD"),
            items=[{"description": "Work", "quantity": 1, "unit_price": price}],
        )
        await db_session.execute(
            update(Invoice).where(Invoice.id == invoice.id).values(status=status, **columns)
        )
        await db_session.commit()
        await db_session.refresh(invoice)
        return invoice

    return _make


async def listed(session) -> list[tuple]:
    return [
        (item["invoice_id"], item["kind"], item["action"])
        for item in (await needs_attention(session))["items"]
    ]


async def test_overdue_is_worst_first_and_carries_the_balance(db_session, make):
    week = await make(due_date=TODAY - timedelta(days=7), amount_paid=Decimal("40.00"))
    # Marked by the sweep already; the one above has not been yet.
    month = await make("overdue", due_date=TODAY - timedelta(days=30), currency_code="EUR")
    await make(due_date=TODAY)
    await make(due_date=TODAY - timedelta(days=9), amount_paid=Decimal("100.00"))
    await make("paid", due_date=TODAY - timedelta(days=9))
    await make("cancelled", due_date=TODAY - timedelta(days=9))
    await make(due_date=TODAY - timedelta(days=9), deleted_at=utc_now())

    result = await needs_attention(db_session)

    assert [item["invoice_id"] for item in result["items"]] == [month.id, week.id]
    worst, partly_paid = result["items"]
    assert (worst["days"], worst["reason"], worst["amount_formatted"]) == (
        30,
        "30 days late",
        "100.00 EUR",
    )
    assert partly_paid == {
        "invoice_id": week.id,
        "invoice_number": week.invoice_number,
        "document_type": "invoice",
        "client_id": week.client_id,
        "client_name": "Acme Corp",
        "recipient_email": "ap@acme.example",
        "amount": "60.00",
        "amount_formatted": "$60.00",
        "currency_code": "USD",
        "kind": "overdue",
        "action": "send_reminder",
        "reason": "7 days late",
        "date": (TODAY - timedelta(days=7)).isoformat(),
        "days": 7,
    }


async def test_overdue_says_when_it_was_last_chased(db_session, make):
    await make(due_date=TODAY - timedelta(days=7), last_reminder_sent_at=utc_now())
    [item] = (await needs_attention(db_session))["items"]
    assert item["reason"] == "7 days late, last reminder today"


async def test_days_late_follow_the_business_calendar(db_session, make, monkeypatch):
    await db_session.execute(update(BusinessProfile).values(business_timezone="Pacific/Auckland"))
    await make(due_date=date(2026, 3, 9))
    # 20:00 UTC on the 9th is already the 10th in Auckland.
    monkeypatch.setattr(
        "invoice_machine.service.reminders.utc_now",
        lambda: datetime.fromisoformat("2026-03-09T20:00:00+00:00"),
    )
    [item] = (await needs_attention(db_session))["items"]
    assert item["reason"] == "1 day late"


async def test_overdue_without_an_address_asks_for_one(db_session, make):
    client = Client(name="No Mail")
    db_session.add(client)
    await db_session.commit()
    invoice = await make(client=client, due_date=TODAY - timedelta(days=2))
    walk_in = await make(client=None, due_date=TODAY - timedelta(days=1))

    assert await listed(db_session) == [
        (invoice.id, "overdue_no_email", "add_email"),
        # No client record to add an address to.
        (walk_in.id, "overdue_no_email", "open"),
    ]

    client.email = "found@example.com"
    await db_session.commit()
    assert (await listed(db_session))[0] == (invoice.id, "overdue", "send_reminder")


async def test_failed_email_is_listed_until_the_document_gets_out(db_session, make):
    invoice = await make(created_at=days_ago(1))
    await record_event(db_session, invoice.id, EMAILED, created_at=days_ago(3))
    await record_event(
        db_session, invoice.id, EMAIL_FAILED, created_at=days_ago(1), error="Mailbox full"
    )
    # Not about delivery, so it must not hide the failure.
    await record_event(db_session, invoice.id, LINK_OPENED)
    [item] = (await needs_attention(db_session))["items"]
    assert (item["kind"], item["action"]) == ("email_failed", "send_email")
    assert item["reason"] == "Email failed yesterday: Mailbox full"

    await record_event(db_session, invoice.id, EMAILED)
    assert await listed(db_session) == []


async def test_marking_a_failed_draft_as_sent_settles_it(db_session, make):
    """The owner mailed the PDF themselves, so there is nothing left to retry."""
    draft = await make("draft")
    await record_event(db_session, draft.id, EMAIL_FAILED, created_at=days_ago(1), error="x")
    assert await listed(db_session) == [(draft.id, "email_failed", "send_email")]

    await InvoiceService.update_invoice(db_session, draft.id, status="sent")
    assert await listed(db_session) == []


async def test_retry_repeats_what_failed(db_session, make):
    late = await make(due_date=TODAY - timedelta(days=5))
    await record_event(db_session, late.id, EMAIL_FAILED, source="reminder", error="x")
    empty = await make("draft")
    await record_event(db_session, empty.id, EMAIL_FAILED, source="schedule", retry=False)

    # One row each: the overdue invoice is not listed a second time.
    assert await listed(db_session) == [
        (late.id, "email_failed", "send_reminder"),
        (empty.id, "email_failed", "review"),
    ]


async def test_a_failed_reminder_goes_away_when_its_due_date_does(db_session, make):
    """Retry would chase the client for an invoice that is no longer due."""
    # The default first reminder goes out before the due date, so a date ahead of today
    # does not by itself make the failure moot.
    due = TODAY + timedelta(days=3)
    invoice = await make(due_date=due)
    await record_event(
        db_session, invoice.id, EMAIL_FAILED, source="reminder", error="x", due_date=due
    )
    assert await listed(db_session) == [(invoice.id, "email_failed", "send_reminder")]

    await InvoiceService.update_invoice(db_session, invoice.id, due_date=TODAY + timedelta(days=60))
    assert await listed(db_session) == []

    # Overdue under the new date counts for itself.
    late = TODAY - timedelta(days=2)
    await InvoiceService.update_invoice(db_session, invoice.id, due_date=late)
    assert await listed(db_session) == [(invoice.id, "overdue", "send_reminder")]


async def test_a_failed_email_without_a_due_date_is_still_listed(db_session, make):
    invoice = await make(due_date=None)
    await record_event(db_session, invoice.id, EMAIL_FAILED, error="x")
    assert await listed(db_session) == [(invoice.id, "email_failed", "send_email")]


async def _unrecorded(session, invoice, session_id="cs_1", days=0.0):
    await record_unrecorded_payment(
        session,
        invoice.id,
        amount=Decimal("80.00"),
        currency_code="EUR",
        session_id=session_id,
        reason="the invoice was cancelled",
    )
    await session.execute(
        update(InvoiceEvent)
        .where(InvoiceEvent.type == PAYMENT_UNRECORDED, InvoiceEvent.invoice_id == invoice.id)
        .values(created_at=days_ago(days))
    )
    await session.commit()


async def test_an_unrecorded_payment_is_listed_first_whatever_the_invoice_became(db_session, make):
    late = await make(due_date=TODAY - timedelta(days=9))
    failed = await make()
    await record_event(db_session, failed.id, EMAIL_FAILED, error="x")
    cancelled = await make("cancelled")
    trashed = await make(deleted_at=utc_now())
    paid = await make("paid")
    for days, invoice in ((3, cancelled), (2, trashed), (1, paid)):
        await _unrecorded(db_session, invoice, days=days)
    # The one reason that matters most, not two rows.
    await _unrecorded(db_session, late)

    result = await needs_attention(db_session)
    assert [(item["invoice_id"], item["kind"]) for item in result["items"]] == [
        (cancelled.id, "payment_unrecorded"),
        (trashed.id, "payment_unrecorded"),
        (paid.id, "payment_unrecorded"),
        (late.id, "payment_unrecorded"),
        (failed.id, "email_failed"),
    ]
    assert result["total"] == 5
    first = result["items"][0]
    # What the client paid, not what the invoice says.
    assert (first["amount"], first["amount_formatted"], first["currency_code"]) == (
        "80.00",
        "80.00 EUR",
        "EUR",
    )
    assert (first["action"], first["days"]) == ("open", 3)
    assert first["reason"] == "Paid online 3 days ago but not recorded: the invoice was cancelled"
    assert [item["in_trash"] for item in result["items"][:3]] == [False, True, False]


async def test_an_unrecorded_payment_stays_until_it_is_settled(db_session, make):
    async def kinds():
        return [kind for _, kind, _ in await listed(db_session)]

    async def pay(invoice, **kwargs):
        await PaymentService.record_payment(
            db_session, invoice.id, "10.00", allow_overpayment=True, **kwargs
        )

    # An earlier payment by hand is about other money.
    by_hand = await make()
    await pay(by_hand)
    await _unrecorded(db_session, by_hand)
    assert await kinds() == ["payment_unrecorded"]
    # The client paying online again does not settle it: that is a double payment.
    await pay(by_hand, provider="stripe", external_id="cs_other")
    assert await kinds() == ["payment_unrecorded"]
    await pay(by_hand)
    assert await kinds() == []

    # Stripe's event resent by hand once the invoice was restored.
    resent = await make()
    await _unrecorded(db_session, resent, session_id="cs_2")
    await pay(resent, provider="stripe", external_id="cs_2")
    assert await kinds() == []

    # A refund happens in Stripe, so time has to settle that one.
    refunded = await make("cancelled")
    await _unrecorded(db_session, refunded, days=29)
    assert await kinds() == ["payment_unrecorded"]
    await _unrecorded(db_session, refunded, days=31)
    assert await kinds() == []


async def test_only_forgotten_drafts_are_listed(db_session, make):
    old = await make("draft", created_at=days_ago(4))
    await make("draft", created_at=days_ago(2))
    # Prepared ahead for next month.
    await make("draft", created_at=days_ago(4), issue_date=TODAY + timedelta(days=10))

    assert await listed(db_session) == [(old.id, "draft", "review")]


async def test_a_draft_from_a_schedule_is_listed_at_once(db_session, acme):
    schedule = await RecurringService.create_schedule(
        db_session,
        client_id=acme.id,
        name="Retainer",
        frequency="monthly",
        schedule_day=1,
        line_items=[{"description": "Retainer", "quantity": 1, "unit_price": "2000"}],
    )
    result = await RecurringService.trigger_schedule(db_session, schedule.id)

    [item] = (await needs_attention(db_session))["items"]
    assert (item["invoice_id"], item["kind"]) == (result["invoice_id"], "draft")
    assert item["reason"] == "Created by a schedule today, not sent"


async def test_quotes_are_listed_by_answer(db_session, make):
    def quote(**columns):
        return make(document_type="quote", **{"due_date": TODAY + timedelta(days=20), **columns})

    silent = await quote(first_sent_at=days_ago(8), issue_date=TODAY - timedelta(days=40))
    await quote(first_sent_at=days_ago(6), issue_date=TODAY - timedelta(days=40))
    await quote(first_sent_at=days_ago(30), due_date=TODAY - timedelta(days=1))
    accepted = await quote(
        quote_response="accepted",
        quote_responded_at=days_ago(2),
        quote_responded_name="Dana Reyes",
        # Too late to answer, not too late to bill.
        due_date=TODAY - timedelta(days=1),
    )
    await quote(
        quote_response="accepted", quote_responded_at=days_ago(2), converted_to_invoice_id=1
    )
    declined = await quote(
        quote_response="declined", quote_responded_at=days_ago(13), first_sent_at=days_ago(20)
    )
    await quote(
        quote_response="declined", quote_responded_at=days_ago(15), first_sent_at=days_ago(20)
    )

    result = await needs_attention(db_session)
    assert [(i["invoice_id"], i["kind"], i["action"]) for i in result["items"]] == [
        (accepted.id, "quote_accepted", "convert"),
        (silent.id, "quote_no_response", "follow_up"),
        (declined.id, "quote_declined", "open"),
    ]
    assert [i["reason"] for i in result["items"]] == [
        "Accepted by Dana Reyes 2 days ago",
        "Sent 8 days ago, no answer yet",
        "Declined 13 days ago",
    ]


async def test_following_up_takes_a_quote_off_the_list(db_session, make):
    quote = await make(
        document_type="quote",
        first_sent_at=days_ago(20),
        due_date=TODAY + timedelta(days=5),
    )
    assert len(await listed(db_session)) == 1
    await record_event(db_session, quote.id, EMAILED)
    assert await listed(db_session) == []


async def test_a_quote_from_before_sends_were_logged_is_not_called_sent(db_session, make):
    await make(
        document_type="quote",
        issue_date=TODAY - timedelta(days=10),
        due_date=TODAY + timedelta(days=5),
    )
    [item] = (await needs_attention(db_session))["items"]
    assert item["reason"] == "Dated 10 days ago, no answer yet"


async def test_kinds_come_in_order_and_a_cut_list_says_so(db_session, make):
    old_draft = await make("draft", created_at=days_ago(9))
    late = [await make(due_date=TODAY - timedelta(days=days)) for days in (3, 2, 1)]
    failed = await make()
    await record_event(db_session, failed.id, EMAIL_FAILED, error="x")

    result = await needs_attention(db_session)
    assert [item["invoice_id"] for item in result["items"]] == [
        failed.id,
        *[invoice.id for invoice in late],
        old_draft.id,
    ]

    cut = await needs_attention(db_session, limit=2)
    assert (len(cut["items"]), cut["total"]) == (2, 5)


async def test_the_number_of_queries_does_not_grow_with_the_list(db_session, make, engine):
    counts = []
    statements: list[str] = []

    @event.listens_for(engine.sync_engine, "before_cursor_execute")
    def count(_conn, _cursor, statement, *_rest):
        statements.append(statement)

    for _ in range(2):
        for days in (3, 4, 5):
            invoice = await make(due_date=TODAY - timedelta(days=days))
            await record_event(db_session, invoice.id, REMINDER_SENT)
        await db_session.commit()
        statements.clear()
        assert (await needs_attention(db_session))["total"] == 3 * (len(counts) + 1)
        counts.append(len(statements))
    assert counts[0] == counts[1]


async def test_mcp_lists_the_same_items(mcp_db):
    from invoice_machine.mcp import analytics_tools, client_tools, invoice_tools

    client = await client_tools.create_client(name="Late Co", email="late@example.com")
    invoice = await invoice_tools.create_invoice(
        client_id=client["id"],
        issue_date=(TODAY - timedelta(days=60)).isoformat(),
        payment_terms_days=30,
        items=[{"description": "Work", "quantity": 1, "unit_price": 10}],
    )
    await invoice_tools.update_invoice(invoice["id"], status="sent")

    result = await analytics_tools.get_needs_attention()
    assert result["total"] == 1
    assert result["items"][0]["action"] == "send_reminder"


async def test_dashboard_overdue_is_the_balance_per_currency(db_session, make):
    from invoice_machine.service.analytics import dashboard_summary

    await make(due_date=TODAY - timedelta(days=1), amount_paid=Decimal("25.00"))
    await make("overdue", due_date=TODAY - timedelta(days=40), currency_code="EUR")
    await make(due_date=TODAY + timedelta(days=1))

    summary = await dashboard_summary(db_session)
    assert (summary["total_outstanding"], summary["total_overdue"]) == ("175.00", "75.00")
    assert summary["by_currency"]["EUR"]["overdue"] == "100.00"


@pytest.mark.parametrize(
    ("exc", "expected"),
    [
        (
            smtplib.SMTPRecipientsRefused({"a@b.com": (550, b"no such user")}),
            "The mail server refused the address: no such user",
        ),
        (
            smtplib.SMTPAuthenticationError(535, b"5.7.8 Bad\r\ncredentials"),
            "The mail server refused the username or password: 5.7.8 Bad credentials",
        ),
        (
            smtplib.SMTPDataError(552, b"too big"),
            "The mail server refused the message (552): too big",
        ),
        (TimeoutError(), "TimeoutError"),
    ],
)
def test_delivery_errors_are_readable(exc, expected):
    """The text is shown on the dashboard, so it must not be a Python repr."""
    from invoice_machine.email import _delivery_error

    assert _delivery_error(exc) == expected
