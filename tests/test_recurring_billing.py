"""Recurring schedules bill each period once, and their emails reach the client."""

from datetime import UTC, date, datetime, timedelta
from types import SimpleNamespace

import pytest
from sqlalchemy import select, update

from invoice_machine.database import Invoice, InvoiceEvent
from invoice_machine.service.clients import ClientService
from invoice_machine.service.events import EMAIL_FAILED, EMAILED, list_events, record_event
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.recurring import RecurringService, retry_failed_auto_emails

ITEMS = [{"description": "Retainer", "quantity": 1, "unit_price": "100"}]


@pytest.fixture
def clock(monkeypatch):
    """Set the business date: clock(2026, 12, 5)."""

    def set_date(year, month, day):
        def now():
            return datetime(year, month, day, 12, 0, tzinfo=UTC)

        monkeypatch.setattr("invoice_machine.service.recurring.utc_now", now)
        monkeypatch.setattr("invoice_machine.service.reminders.utc_now", now)

    return set_date


@pytest.fixture
def make_schedule(db_session, business_profile, client_record):
    async def make(**fields):
        fields = {
            "client_id": client_record.id,
            "name": "Retainer",
            "frequency": "monthly",
            "line_items": ITEMS,
            **fields,
        }
        return await RecurringService.create_schedule(db_session, **fields)

    return make


async def _run(session) -> list[str]:
    """Process due schedules and return the dates billed."""
    results = await RecurringService.process_due_schedules(session)
    assert all(result["success"] for result in results), results
    return [result["issue_date"] for result in results]


class TestCadenceChanges:
    @pytest.mark.asyncio
    async def test_moving_the_day_after_billing_does_not_bill_the_month_twice(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 12, 1)
        schedule = await make_schedule(schedule_day=1)
        assert await _run(db_session) == ["2026-12-01"]
        assert schedule.last_period_date == date(2026, 12, 1)

        clock(2026, 12, 5)
        updated = await RecurringService.update_schedule(db_session, schedule.id, schedule_day=15)
        assert updated.next_invoice_date == date(2027, 1, 15)

        clock(2026, 12, 16)
        assert await _run(db_session) == []

    @pytest.mark.asyncio
    async def test_moving_the_day_before_billing_does_not_skip_the_month(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 11, 28)
        schedule = await make_schedule(schedule_day=28)
        assert await _run(db_session) == ["2026-11-28"]

        clock(2026, 12, 16)
        await RecurringService.update_schedule(db_session, schedule.id, schedule_day=5)
        assert await _run(db_session) == ["2026-12-16"]
        assert schedule.next_invoice_date == date(2027, 1, 5)

    @pytest.mark.asyncio
    async def test_a_schedule_that_never_billed_can_still_start_this_month(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 12, 5)
        schedule = await make_schedule(schedule_day=1)
        assert schedule.next_invoice_date == date(2027, 1, 1)

        updated = await RecurringService.update_schedule(db_session, schedule.id, schedule_day=15)
        assert updated.next_invoice_date == date(2026, 12, 15)

    @pytest.mark.asyncio
    async def test_schedule_billed_before_periods_were_recorded_is_not_billed_twice(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 12, 1)
        schedule = await make_schedule(schedule_day=1)
        await _run(db_session)
        schedule.last_period_date = None  # as migration 024 leaves existing rows
        await db_session.commit()

        clock(2026, 12, 5)
        updated = await RecurringService.update_schedule(db_session, schedule.id, schedule_day=15)
        assert updated.next_invoice_date == date(2027, 1, 15)

    @pytest.mark.asyncio
    async def test_missed_periods_survive_a_day_change(self, db_session, make_schedule, clock):
        clock(2026, 10, 1)
        schedule = await make_schedule(schedule_day=1)
        await _run(db_session)

        # Down since October: November and December are both still owed.
        clock(2026, 12, 20)
        await RecurringService.update_schedule(db_session, schedule.id, schedule_day=10)
        assert await _run(db_session) == ["2026-11-10", "2026-12-10"]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("fields", "billed", "today", "change", "expected"),
        [
            # Wednesday to Monday, asked for on Thursday: next week, not this one again.
            (
                {"frequency": "weekly", "schedule_day": 2},
                (2026, 12, 16),
                (2026, 12, 17),
                {"schedule_day": 0},
                date(2026, 12, 21),
            ),
            (
                {"frequency": "quarterly", "schedule_day": 1},
                (2026, 10, 1),
                (2026, 11, 3),
                {"quarter_month": 2},
                date(2027, 2, 1),
            ),
            (
                {"frequency": "yearly", "schedule_day": 1, "schedule_month": 3},
                (2026, 3, 1),
                (2026, 4, 10),
                {"schedule_month": 6},
                date(2027, 6, 1),
            ),
        ],
    )
    async def test_realigns_within_the_pending_period(
        self, db_session, make_schedule, clock, fields, billed, today, change, expected
    ):
        clock(*billed)
        schedule = await make_schedule(next_invoice_date=date(*billed), **fields)
        assert await _run(db_session) == [date(*billed).isoformat()]

        clock(*today)
        updated = await RecurringService.update_schedule(db_session, schedule.id, **change)
        assert updated.next_invoice_date == expected

    @pytest.mark.asyncio
    async def test_new_frequency_starts_after_the_day_already_billed(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 12, 15)
        schedule = await make_schedule(schedule_day=15)
        assert await _run(db_session) == ["2026-12-15"]

        updated = await RecurringService.update_schedule(
            db_session, schedule.id, frequency="yearly", schedule_month=12
        )
        assert updated.next_invoice_date == date(2027, 12, 15)

    @pytest.mark.asyncio
    async def test_new_frequency_does_not_back_bill_the_period_already_covered(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 12, 1)
        schedule = await make_schedule(schedule_day=1)
        await _run(db_session)

        clock(2026, 12, 16)  # a Wednesday
        updated = await RecurringService.update_schedule(
            db_session, schedule.id, frequency="weekly", schedule_day=0
        )
        assert updated.next_invoice_date == date(2026, 12, 21)

    @pytest.mark.asyncio
    async def test_new_frequency_picks_up_from_a_missed_period(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 11, 1)
        schedule = await make_schedule(schedule_day=1)
        await _run(db_session)

        # December 1 was missed; November is paid for and must not be billed by the week.
        clock(2026, 12, 5)
        updated = await RecurringService.update_schedule(
            db_session, schedule.id, frequency="weekly", schedule_day=1
        )
        assert updated.next_invoice_date == date(2026, 12, 1)

    @pytest.mark.asyncio
    async def test_explicit_next_date_wins(self, db_session, make_schedule, clock):
        clock(2026, 12, 1)
        schedule = await make_schedule(schedule_day=1)
        await _run(db_session)

        updated = await RecurringService.update_schedule(
            db_session, schedule.id, schedule_day=15, next_invoice_date=date(2027, 3, 3)
        )
        assert updated.next_invoice_date == date(2027, 3, 3)

    @pytest.mark.asyncio
    async def test_manual_trigger_does_not_count_as_a_billed_period(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 12, 5)
        schedule = await make_schedule(schedule_day=1)
        result = await RecurringService.trigger_schedule(db_session, schedule.id)

        assert result["success"] is True
        await db_session.refresh(schedule)
        assert schedule.last_period_date is None
        assert schedule.next_invoice_date == date(2027, 1, 1)

    @pytest.mark.asyncio
    async def test_manual_trigger_of_a_due_schedule_bills_that_period(
        self, db_session, make_schedule, clock
    ):
        clock(2026, 11, 22)
        schedule = await make_schedule(schedule_day=22)
        await _run(db_session)

        clock(2026, 12, 22)
        await RecurringService.trigger_schedule(db_session, schedule.id)
        assert schedule.last_period_date == date(2026, 12, 22)
        updated = await RecurringService.update_schedule(
            db_session, schedule.id, frequency="yearly", schedule_month=12
        )
        assert updated.next_invoice_date == date(2027, 12, 22)
        assert await _run(db_session) == []


class TestOwnerActsDuringCatchUp:
    """Catch-up runs while the app is in use, and each email takes seconds."""

    @pytest.fixture
    async def behind(self, db_session, emailing_schedule, mail, clock, session_maker, monkeypatch):
        """Three missed periods; ``act(session, schedule_id)`` runs during the first email."""
        clock(2026, 12, 22)
        emailing_schedule.next_invoice_date = date(2026, 10, 1)
        await db_session.commit()
        schedule_id = emailing_schedule.id

        async def catch_up(act):
            from invoice_machine.email import EmailService

            deliver = EmailService.send_invoice
            waiting = [act]

            async def send(self, invoice, **kwargs):
                if waiting:
                    async with session_maker() as owner:
                        await waiting.pop()(owner, schedule_id)
                return await deliver(self, invoice, **kwargs)

            monkeypatch.setattr(EmailService, "send_invoice", send)
            return await _run(db_session)

        return catch_up

    @pytest.mark.asyncio
    async def test_a_pause_stops_the_remaining_periods(self, db_session, behind, mail):
        assert await behind(RecurringService.pause_schedule) == ["2026-10-01"]
        assert len(mail.sent) == 1

    @pytest.mark.asyncio
    async def test_a_trashed_client_is_not_billed_further(self, db_session, behind, client_record):
        async def trash(session, schedule_id):
            await ClientService.delete_client(session, client_record.id)

        assert await behind(trash) == ["2026-10-01"]

    @pytest.mark.asyncio
    async def test_a_manual_trigger_does_not_bill_a_period_twice(self, db_session, behind):
        # The trigger takes November, so only December is left.
        assert await behind(RecurringService.trigger_schedule) == ["2026-10-01", "2026-12-01"]

    @pytest.mark.asyncio
    async def test_a_new_price_applies_to_the_remaining_periods(self, db_session, behind):
        async def raise_price(session, schedule_id):
            items = [{**ITEMS[0], "unit_price": "250"}]
            await RecurringService.update_schedule(session, schedule_id, line_items=items)

        await behind(raise_price)
        totals = await db_session.execute(select(Invoice.total).order_by(Invoice.issue_date))
        assert list(totals.scalars()) == [100, 250, 250]

    @pytest.mark.asyncio
    async def test_deleting_the_schedule_ends_the_catch_up(self, db_session, behind):
        assert await behind(RecurringService.delete_schedule) == ["2026-10-01"]


class TestCreateDefaults:
    @pytest.mark.asyncio
    async def test_first_date_alone_sets_the_monthly_day(self, db_session, make_schedule, clock):
        clock(2027, 1, 20)
        schedule = await make_schedule(next_invoice_date=date(2027, 1, 20))
        assert await _run(db_session) == ["2027-01-20"]

        clock(2027, 2, 2)
        assert await _run(db_session) == []
        assert schedule.next_invoice_date == date(2027, 2, 20)

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("frequency", "first", "expected"),
        [
            ("daily", date(2027, 5, 20), (1, None, 1)),
            ("weekly", date(2027, 5, 20), (3, None, 1)),
            ("quarterly", date(2027, 5, 20), (20, None, 2)),
            ("yearly", date(2027, 5, 20), (20, 5, 1)),
        ],
    )
    async def test_first_date_alone_sets_the_other_cadences(
        self, make_schedule, frequency, first, expected
    ):
        schedule = await make_schedule(frequency=frequency, next_invoice_date=first)
        assert (
            schedule.schedule_day,
            schedule.schedule_month,
            schedule.quarter_month,
        ) == expected

    @pytest.mark.asyncio
    async def test_an_explicit_day_may_differ_from_the_first_date(self, make_schedule):
        """Billing today and then on the 1st is a legitimate request."""
        schedule = await make_schedule(schedule_day=1, next_invoice_date=date(2027, 1, 20))
        assert schedule.schedule_day == 1

    @pytest.mark.asyncio
    async def test_day_defaults_to_the_first(self, make_schedule):
        assert (await make_schedule()).schedule_day == 1

    @pytest.mark.asyncio
    async def test_currency_falls_back_to_client_then_business(
        self, db_session, business_profile, client_record, make_schedule
    ):
        business_profile.default_currency_code = "GBP"
        await db_session.commit()
        assert (await make_schedule()).currency_code == "GBP"

        client_record.preferred_currency = "EUR"
        await db_session.commit()
        assert (await make_schedule()).currency_code == "EUR"
        assert (await make_schedule(currency_code="cad")).currency_code == "CAD"

    @pytest.mark.asyncio
    async def test_currency_is_validated_on_update(self, db_session, make_schedule):
        schedule = await make_schedule()
        with pytest.raises(ValueError, match="3-letter"):
            await RecurringService.update_schedule(db_session, schedule.id, currency_code="U$")
        updated = await RecurringService.update_schedule(
            db_session, schedule.id, currency_code="eur"
        )
        assert updated.currency_code == "EUR"

    @pytest.mark.asyncio
    async def test_empty_line_items_are_refused(self, db_session, make_schedule):
        with pytest.raises(ValueError, match="at least one line item"):
            await make_schedule(line_items=[])
        schedule = await make_schedule()
        with pytest.raises(ValueError, match="at least one line item"):
            await RecurringService.update_schedule(db_session, schedule.id, line_items=[])


class TestTrigger:
    @pytest.mark.asyncio
    async def test_numbering_collision_is_invisible(
        self, db_session, make_schedule, clock, monkeypatch
    ):
        """The retry rolls back, which used to expire the schedule mid-trigger."""
        from invoice_machine.service import invoices

        clock(2026, 12, 5)
        schedule = await make_schedule(schedule_day=5)
        taken = await RecurringService.trigger_schedule(db_session, schedule.id)

        real = invoices.generate_invoice_number
        calls = []

        async def collide_once(session, issue_date, document_type="invoice"):
            calls.append(issue_date)
            if len(calls) == 1:
                return taken["invoice_number"]
            return await real(session, issue_date, document_type)

        monkeypatch.setattr(invoices, "generate_invoice_number", collide_once)
        result = await RecurringService.trigger_schedule(db_session, schedule.id)

        assert len(calls) == 2
        assert result["success"] is True, result
        assert result["next_invoice_date"] == "2027-01-05"

    @pytest.mark.asyncio
    async def test_unexpected_errors_do_not_leak_internals(
        self, db_session, make_schedule, monkeypatch
    ):
        from invoice_machine.service import invoices

        schedule = await make_schedule()

        async def explode(*args, **kwargs):
            raise RuntimeError("greenlet_spawn has not been called")

        monkeypatch.setattr(invoices, "generate_invoice_number", explode)
        result = await RecurringService.trigger_schedule(db_session, schedule.id)

        assert result["success"] is False
        assert "greenlet" not in result["error"]


@pytest.fixture
def mail(monkeypatch):
    """Deliver to a list instead of a server; set mail.error to make sending fail."""

    box = SimpleNamespace(sent=[], attempts=0, error=None)

    async def send(self, invoice, *, subject=None, body=None, **kwargs):
        box.attempts += 1
        if isinstance(box.error, Exception):
            raise box.error
        if box.error:
            return {"success": False, "error": box.error}
        box.sent.append({"subject": subject, "body": body})
        return {"success": True, "recipient": invoice.client_email}

    async def no_pdf(session, invoice, **kwargs):
        return "pdfs/x.pdf"

    monkeypatch.setattr("invoice_machine.pdf.generator.store_invoice_pdf", no_pdf)
    monkeypatch.setattr("invoice_machine.email.EmailService.send_invoice", send)
    return box


@pytest.fixture
async def emailing_schedule(db_session, business_profile, make_schedule):
    business_profile.smtp_enabled = 1
    await db_session.commit()
    return await make_schedule(auto_email_enabled=1)


class TestAutoEmail:
    @pytest.mark.asyncio
    async def test_custom_templates_are_expanded(
        self, db_session, business_profile, make_schedule, mail
    ):
        business_profile.smtp_enabled = 1
        await db_session.commit()
        schedule = await make_schedule(
            auto_email_enabled=1,
            line_items=[{"description": "Retainer\nDecember", "quantity": 1, "unit_price": "100"}],
            email_subject_template="Invoice {invoice_number} from {business_name}: {line_items}",
            email_body_template="Hi {client_name}, {total} please.",
        )
        result = await RecurringService.trigger_schedule(db_session, schedule.id)

        assert result["emailed"] is True
        assert mail.sent == [
            {
                "subject": f"Invoice {result['invoice_number']} from Test Business LLC: "
                "Retainer December",
                "body": "Hi John Doe, $100.00 please.",
            }
        ]

    @pytest.mark.asyncio
    @pytest.mark.parametrize("error", ["connection refused", RuntimeError("connection refused")])
    async def test_failure_is_recorded_on_the_invoice(
        self, db_session, emailing_schedule, mail, error
    ):
        mail.error = error
        schedule_id = emailing_schedule.id
        result = await RecurringService.trigger_schedule(db_session, schedule_id)

        assert result["success"] is True
        assert (result["emailed"], result["email_error"]) == (False, "connection refused")
        events = await list_events(db_session, result["invoice_id"])
        [failure] = [event for event in events if event["type"] == EMAIL_FAILED]
        assert failure["detail"] == {
            "error": "connection refused",
            "recipient": "john@acme.com",
            "source": "schedule",
            "schedule_id": schedule_id,
        }

    @pytest.mark.asyncio
    async def test_a_raising_send_does_not_stop_the_catch_up(
        self, db_session, emailing_schedule, mail, clock
    ):
        """The rollback after a failure expires the schedule the loop still reads."""
        clock(2026, 12, 5)
        emailing_schedule.next_invoice_date = date(2026, 11, 1)
        await db_session.commit()
        mail.error = RuntimeError("renderer exploded")

        assert await _run(db_session) == ["2026-11-01", "2026-12-01"]

    @pytest.mark.asyncio
    async def test_schedule_without_items_is_not_emailed(
        self, db_session, emailing_schedule, mail, clock
    ):
        """Saved before empty schedules were refused. The draft is still made, but not sent."""
        clock(2026, 12, 5)
        emailing_schedule.line_items = None
        await db_session.commit()
        result = await RecurringService.trigger_schedule(db_session, emailing_schedule.id)

        assert result["success"] is True
        assert "no line items" in result["email_error"]
        assert await retry_failed_auto_emails(db_session) == []
        assert mail.attempts == 0


class TestRetryFailedAutoEmails:
    async def _failed(self, session, schedule, mail) -> int:
        mail.error = "connection refused"
        result = await RecurringService.trigger_schedule(session, schedule.id)
        assert result["emailed"] is False
        return result["invoice_id"]

    @pytest.mark.asyncio
    async def test_resends_once_the_server_is_back(self, db_session, emailing_schedule, mail):
        invoice_id = await self._failed(db_session, emailing_schedule, mail)
        mail.error = None

        (result,) = await retry_failed_auto_emails(db_session)

        assert (result["invoice_id"], result["success"], result["attempt"]) == (invoice_id, True, 2)
        assert (await db_session.get(Invoice, invoice_id)).status == "sent"
        assert await retry_failed_auto_emails(db_session) == []
        assert len(mail.sent) == 1

    @pytest.mark.asyncio
    async def test_gives_up_after_five_attempts(self, db_session, emailing_schedule, mail):
        await self._failed(db_session, emailing_schedule, mail)
        for _ in range(8):
            await retry_failed_auto_emails(db_session)
        assert mail.attempts == 5

    @pytest.mark.asyncio
    async def test_one_failure_does_not_stop_the_others(self, db_session, emailing_schedule, mail):
        await self._failed(db_session, emailing_schedule, mail)
        await self._failed(db_session, emailing_schedule, mail)
        mail.error = RuntimeError("still down")

        results = await retry_failed_auto_emails(db_session)
        assert [result["error"] for result in results] == ["still down", "still down"]

    @pytest.mark.asyncio
    async def test_old_failures_are_left_alone(self, db_session, emailing_schedule, mail):
        await self._failed(db_session, emailing_schedule, mail)
        old = (await db_session.execute(select(InvoiceEvent.created_at))).scalars().all()[-1]
        await db_session.execute(update(InvoiceEvent).values(created_at=old - timedelta(days=8)))
        await db_session.commit()

        assert await retry_failed_auto_emails(db_session) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "takeover",
        [(EMAILED, {}), (EMAIL_FAILED, {"error": "bad address"})],
        ids=["sent by hand", "failed by hand"],
    )
    async def test_a_later_manual_email_ends_the_retries(
        self, db_session, emailing_schedule, mail, takeover
    ):
        invoice_id = await self._failed(db_session, emailing_schedule, mail)
        event_type, detail = takeover
        await record_event(db_session, invoice_id, event_type, **detail)
        await db_session.commit()

        assert await retry_failed_auto_emails(db_session) == []

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        "change", ["sent", "trashed", "client trashed", "opted out", "no smtp", "no address"]
    )
    async def test_does_not_send_when_it_no_longer_should(
        self, db_session, business_profile, client_record, emailing_schedule, mail, change
    ):
        invoice_id = await self._failed(db_session, emailing_schedule, mail)
        attempts = mail.attempts
        invoice = await db_session.get(Invoice, invoice_id)
        if change == "sent":
            invoice.status = "sent"
        elif change == "trashed":
            invoice.deleted_at = datetime.now(UTC)
        elif change == "client trashed":
            client_record.deleted_at = datetime.now(UTC)
        elif change == "opted out":
            emailing_schedule.auto_email_enabled = 0
        elif change == "no smtp":
            business_profile.smtp_enabled = 0
        else:
            invoice.client_email = client_record.email = None
        await db_session.commit()

        assert await retry_failed_auto_emails(db_session) == []
        assert mail.attempts == attempts

    @pytest.mark.asyncio
    async def test_an_invoice_the_owner_is_editing_is_not_sent(
        self, db_session, emailing_schedule, mail
    ):
        invoice_id = await self._failed(db_session, emailing_schedule, mail)
        await retry_failed_auto_emails(db_session)
        assert mail.attempts == 2, "a failed attempt is not an edit"

        await InvoiceService.add_item(db_session, invoice_id, "TODO hours??")
        mail.error = None
        assert await retry_failed_auto_emails(db_session) == []
        assert mail.attempts == 2

    @pytest.mark.asyncio
    async def test_never_raises(self, db_session, emailing_schedule, mail, monkeypatch):
        await self._failed(db_session, emailing_schedule, mail)

        async def explode(*args, **kwargs):
            raise RuntimeError("database is locked")

        monkeypatch.setattr("invoice_machine.service.recurring.run_per_row", explode)
        assert await retry_failed_auto_emails(db_session) == []
