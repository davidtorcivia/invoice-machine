"""What is recorded when the mail server, the owner or a shutdown gets in the way of a send.

These talk SMTP to a server on localhost: which side of the final answer a connection is
lost on decides whether a retry is safe, and a stubbed smtplib cannot tell.
"""

import asyncio
import json
import re
import socketserver
import threading
import time
from datetime import timedelta
from pathlib import Path
from types import SimpleNamespace

import anyio
import pytest
from sqlalchemy import delete, select, update

import invoice_machine.database as db
from invoice_machine import app_runtime, shutdown
from invoice_machine.database import Invoice, InvoiceEvent, Payment
from invoice_machine.service.attention import needs_attention
from invoice_machine.service.email import send_invoice_email
from invoice_machine.service.events import list_events
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.payments import PaymentService
from invoice_machine.service.recurring import RecurringService, retry_failed_auto_emails
from invoice_machine.service.reminders import business_today, send_due_reminders, send_reminder_now
from invoice_machine.utils import utc_now


class _Session(socketserver.StreamRequestHandler):
    """One SMTP conversation, following the server's script."""

    def say(self, text: str) -> None:
        self.wfile.write(text.encode() + b"\r\n")

    def handle(self) -> None:
        mail = self.server.mail
        to: list[str] = []
        self.say("220 test")
        try:
            while line := self.rfile.readline().decode().strip():
                verb = line.upper()
                if verb.startswith("RCPT"):
                    address = re.search("<(.+)>", line)[1]
                    if address in mail.refuse:
                        self.say("550 no such user")
                        continue
                    to.append(address)
                    self.say("250 ok")
                elif verb == "DATA":
                    if mail.silent_before_data:
                        mail.release.wait(5)
                        return
                    self.say("354 go on")
                    if not self._take_message(mail, to):
                        return
                elif verb == "QUIT":
                    self.say("221 bye")
                    return
                else:
                    self.say("250 ok")
        except OSError:
            pass  # The client gave up on us, which is what some tests are about.

    def _take_message(self, mail, to: list[str]) -> bool:
        body = b""
        while (line := self.rfile.readline()) != b".\r\n":
            if not line:
                return False
            body += line
        mail.received.append(SimpleNamespace(to=to, body=body.decode()))
        if mail.during:
            mail.during(len(mail.received))
        if mail.after_data == "drop":
            return False
        if mail.after_data == "silent":
            mail.release.wait(5)
            return False
        if mail.after_data == "late":
            time.sleep(0.5)
        self.say("250 queued")
        return True


@pytest.fixture
def mail(monkeypatch):
    """A mail server whose behaviour each test scripts."""
    state = SimpleNamespace(
        received=[],
        refuse=set(),
        after_data="ok",
        silent_before_data=False,
        during=None,
        release=threading.Event(),
    )
    server = socketserver.ThreadingTCPServer(("127.0.0.1", 0), _Session)
    server.daemon_threads = True
    server.mail = state
    threading.Thread(target=server.serve_forever, args=(0.01,), daemon=True).start()
    state.port = server.server_address[1]
    # Loopback is refused in production.
    monkeypatch.setattr("invoice_machine.email._validate_smtp_target", lambda *a: None)
    monkeypatch.setattr("invoice_machine.email.SMTP_SEND_TIMEOUT_SECONDS", 0.2)
    monkeypatch.setattr("invoice_machine.email.SMTP_ACCEPT_TIMEOUT_SECONDS", 2)
    yield state
    state.release.set()
    server.shutdown()
    server.server_close()


@pytest.fixture
def renders(monkeypatch, tmp_path):
    """The totals PDFs were rendered with; everything but WeasyPrint is real."""
    totals = []

    async def render(session, invoice):
        totals.append(invoice.total)
        (tmp_path / f"{invoice.id}.pdf").write_bytes(b"%PDF-1.4")
        return f"pdfs/{invoice.id}.pdf"

    settings = SimpleNamespace(pdf_dir=Path(tmp_path))
    monkeypatch.setattr("invoice_machine.pdf.generator.settings", settings)
    monkeypatch.setattr("invoice_machine.email.settings", settings)
    monkeypatch.setattr("invoice_machine.pdf.generator.generate_pdf", render)
    return totals


@pytest.fixture
async def session(db_session, session_maker, business_profile, mail, renders, monkeypatch):
    """A session on a database whose mail goes to the test server."""
    monkeypatch.setattr(db, "async_session_maker", session_maker)
    business_profile.smtp_enabled = 1
    business_profile.smtp_host = "127.0.0.1"
    business_profile.smtp_port = mail.port
    business_profile.smtp_use_tls = 0
    business_profile.smtp_from_email = "billing@example.com"
    business_profile.reminders_enabled = 1
    business_profile.reminder_offsets = json.dumps([-3, 1, 7, 14])
    await db_session.commit()
    return db_session


@pytest.fixture
def make(session, client_record):
    async def _make(price="100", *, late=None, status=None):
        """An invoice; ``late`` is how many days overdue."""
        dates = {}
        if late is not None:
            today = await business_today(session)
            dates = {
                "issue_date": today - timedelta(days=late + 30),
                "due_date": today - timedelta(days=late),
            }
        invoice = await InvoiceService.create_invoice(
            session,
            client_id=client_record.id,
            items=[{"description": "Work", "quantity": 1, "unit_price": price}],
            **dates,
        )
        status = status or ("overdue" if late is not None else None)
        if status:
            await InvoiceService.update_invoice(session, invoice.id, status=status)
        # Plain values: a send expires the row this session holds.
        return SimpleNamespace(
            id=invoice.id, item_id=invoice.items[0].id, due_date=invoice.due_date
        )

    return _make


def _meanwhile(mail, session_maker, action, *, message=1):
    """Run ``action(session)`` from another session while that message is being delivered."""
    loop = asyncio.get_running_loop()

    async def act():
        async with session_maker() as other:
            await action(other)

    def during(count):
        if count == message:
            asyncio.run_coroutine_threadsafe(act(), loop).result(5)

    mail.during = during


async def _reload(session_maker, invoice_id):
    async with session_maker() as fresh:
        invoice = await fresh.get(Invoice, invoice_id)
        payments = (
            await fresh.scalars(select(Payment.amount).where(Payment.invoice_id == invoice_id))
        ).all()
        events = await list_events(fresh, invoice_id)
    return invoice, [str(amount) for amount in payments], events


class TestChangesDuringTheSend:
    """A send takes seconds, and the owner can act on the invoice meanwhile."""

    async def test_a_plain_send_ends_sent_with_its_pdf_fresh(self, session, make, session_maker):
        draft = await make()
        result = await send_invoice_email(session, draft.id)
        assert result["status_updated"] == "sent"
        invoice, _, _ = await _reload(session_maker, draft.id)
        assert invoice.status == "sent"
        assert invoice.first_sent_at is not None
        assert not invoice.needs_pdf_regeneration

    async def test_a_draft_marked_paid_keeps_its_status_and_payment(
        self, session, make, mail, session_maker
    ):
        draft = await make()
        _meanwhile(
            mail,
            session_maker,
            lambda other: InvoiceService.update_invoice(other, draft.id, status="paid"),
        )
        result = await send_invoice_email(session, draft.id)

        assert result["success"] is True
        assert "status_updated" not in result
        invoice, payments, events = await _reload(session_maker, draft.id)
        assert (invoice.status, str(invoice.amount_paid), payments) == (
            "paid",
            "100.00",
            ["100.00"],
        )
        assert invoice.paid_at is not None
        assert invoice.first_sent_at is not None
        assert "payment_deleted" not in [event["type"] for event in events]
        # The PDF that went out does not say it is paid.
        assert invoice.needs_pdf_regeneration

    async def test_a_cancelled_draft_stays_cancelled(self, session, make, mail, session_maker):
        draft = await make()
        _meanwhile(
            mail,
            session_maker,
            lambda other: InvoiceService.update_invoice(other, draft.id, status="cancelled"),
        )
        assert (await send_invoice_email(session, draft.id))["success"] is True
        invoice, _, _ = await _reload(session_maker, draft.id)
        assert invoice.status == "cancelled"

    @pytest.mark.parametrize("status", ["draft", "sent"])
    async def test_an_edit_leaves_the_pdf_stale(
        self, session, make, mail, session_maker, renders, status
    ):
        invoice = await make(status=status)
        _meanwhile(
            mail,
            session_maker,
            lambda other: InvoiceService.update_item(other, invoice.item_id, unit_price="250"),
        )
        await send_invoice_email(session, invoice.id)
        stored, _, _ = await _reload(session_maker, invoice.id)
        assert stored.status == "sent"
        assert stored.needs_pdf_regeneration

        async with session_maker() as later:
            await send_invoice_email(later, invoice.id)
        assert [str(total) for total in renders] == ["100.00", "250.00"]
        assert "$250.00" in mail.received[1].body

    async def test_a_payment_during_a_reminder_leaves_the_pdf_stale(
        self, session, make, mail, session_maker
    ):
        late = await make(late=8)
        _meanwhile(
            mail, session_maker, lambda other: PaymentService.record_payment(other, late.id, "40")
        )
        assert (await send_reminder_now(session, late.id))["success"] is True
        invoice, _, _ = await _reload(session_maker, late.id)
        assert str(invoice.amount_paid) == "40.00"
        assert invoice.needs_pdf_regeneration
        assert invoice.reminders_sent_list == [-3, 1, 7]

    async def test_a_plain_reminder_leaves_the_pdf_fresh(self, session, make, session_maker):
        late = await make(late=8)
        await send_reminder_now(session, late.id)
        invoice, _, _ = await _reload(session_maker, late.id)
        assert not invoice.needs_pdf_regeneration

    @pytest.mark.parametrize("after_data", ["ok", "drop"])
    async def test_a_due_date_moved_during_a_reminder_gets_its_own_reminders(
        self, session, make, mail, session_maker, after_data
    ):
        """Moving it restarts them; the finished send must not mark them as sent again."""
        late = await make(late=8)
        today = await business_today(session)
        mail.after_data = after_data
        _meanwhile(
            mail,
            session_maker,
            lambda other: InvoiceService.update_invoice(
                other, late.id, due_date=today + timedelta(days=1)
            ),
        )
        await send_due_reminders(session, today=today)
        invoice, _, _ = await _reload(session_maker, late.id)
        # Three days before the new date has passed already; the rest are still to come.
        assert invoice.reminders_sent_list == [-3]
        async with session_maker() as later:
            (result,) = await send_due_reminders(later, today=today + timedelta(days=2))
        assert result["offset"] == 1

    async def test_a_payment_during_an_unanswered_reminder_leaves_the_pdf_stale(
        self, session, make, mail, session_maker
    ):
        late = await make(late=8)
        mail.after_data = "drop"
        _meanwhile(
            mail, session_maker, lambda other: PaymentService.record_payment(other, late.id, "40")
        )
        assert (await send_reminder_now(session, late.id))["success"] is False
        invoice, _, _ = await _reload(session_maker, late.id)
        assert invoice.needs_pdf_regeneration
        assert invoice.reminders_sent_list == [-3, 1, 7]


class TestChangesDuringTheSweep:
    """The sweep reads its list once and can take minutes to work through it."""

    @pytest.mark.parametrize("change", ["paid", "cancelled", "trashed", "reminded"])
    async def test_an_invoice_settled_meanwhile_is_not_chased(
        self, session, make, mail, session_maker, change
    ):
        first, second = await make(late=8), await make(late=8)
        actions = {
            "paid": lambda other: PaymentService.record_payment(other, second.id, "100"),
            "cancelled": lambda other: InvoiceService.update_invoice(
                other, second.id, status="cancelled"
            ),
            "trashed": lambda other: InvoiceService.delete_invoice(other, second.id),
            "reminded": lambda other: send_reminder_now(other, second.id),
        }
        _meanwhile(mail, session_maker, actions[change])

        results = await send_due_reminders(session)

        assert [(r["invoice_id"], r["success"]) for r in results] == [(first.id, True)]
        assert len(mail.received) == (2 if change == "reminded" else 1)

    async def test_a_new_price_reaches_the_reminder_and_its_pdf(
        self, session, make, mail, session_maker, renders
    ):
        await make(late=8)
        second = await make(late=8)
        _meanwhile(
            mail,
            session_maker,
            lambda other: InvoiceService.update_item(other, second.item_id, unit_price="70"),
        )
        await send_due_reminders(session)
        assert "$70.00" in mail.received[1].body
        assert str(renders[-1]) == "70.00"


class TestUnansweredMessage:
    """Whether a lost connection may be retried depends on how far the message got."""

    async def _schedule(self, session, client_record):
        schedule = await RecurringService.create_schedule(
            session,
            client_id=client_record.id,
            name="Retainer",
            frequency="monthly",
            schedule_day=1,
            line_items=[{"description": "Retainer", "quantity": 1, "unit_price": "500"}],
            auto_email_enabled=True,
        )
        return await RecurringService.trigger_schedule(session, schedule.id)

    async def test_a_late_answer_is_waited_for(self, session, make, mail):
        """Later than any other step may take, as when a server scans the attachment."""
        mail.after_data = "late"
        result = await send_invoice_email(session, (await make()).id)
        assert result["success"] is True, result
        assert len(mail.received) == 1

    @pytest.mark.parametrize("after_data", ["drop", "silent"])
    async def test_a_scheduled_invoice_that_may_have_arrived_is_not_sent_again(
        self, session, client_record, mail, monkeypatch, after_data
    ):
        monkeypatch.setattr("invoice_machine.email.SMTP_ACCEPT_TIMEOUT_SECONDS", 0.4)
        mail.after_data = after_data
        result = await self._schedule(session, client_record)
        assert "may have been delivered" in result["email_error"]

        assert await retry_failed_auto_emails(session) == []
        assert len(mail.received) == 1
        failed = (await list_events(session, result["invoice_id"]))[0]
        assert failed["type"] == "email_failed"
        assert failed["detail"]["retry"] is False
        assert failed["detail"]["error"] == result["email_error"]

    async def test_a_timeout_before_the_message_is_retried(self, session, client_record, mail):
        mail.silent_before_data = True
        result = await self._schedule(session, client_record)
        assert result["emailed"] is False
        failed = (await list_events(session, result["invoice_id"]))[0]
        assert "retry" not in failed["detail"]

        mail.silent_before_data = False
        (retried,) = await retry_failed_auto_emails(session)
        assert retried["success"] is True
        assert len(mail.received) == 1

    async def test_a_reminder_that_may_have_arrived_is_not_repeated_daily(
        self, session, make, mail, session_maker
    ):
        mail.after_data = "drop"
        late = await make(late=8)
        today = await business_today(session)
        for day in range(4):
            await send_due_reminders(session, today=today + timedelta(days=day))
        assert len(mail.received) == 1
        invoice, _, _ = await _reload(session_maker, late.id)
        assert invoice.reminders_sent_list == [-3, 1, 7]
        # Nothing says it was delivered, so nothing may claim that it was.
        assert invoice.last_reminder_sent_at is None

    async def test_a_reminder_that_did_not_leave_is_retried(self, session, make, mail):
        mail.silent_before_data = True
        await make(late=8)
        today = await business_today(session)
        (failed,) = await send_due_reminders(session, today=today)
        assert failed["success"] is False
        mail.silent_before_data = False
        (sent,) = await send_due_reminders(session, today=today + timedelta(days=1))
        assert sent["success"] is True

    async def test_the_message_arrives_as_written(self, session, make, mail):
        """A line that is only a dot would end the message if it were not escaped."""
        await send_invoice_email(session, (await make()).id, body=".\nstill here\n.end")
        assert "\r\n..\r\nstill here\r\n..end" in mail.received[0].body


async def test_a_partly_refused_send_says_who_was_refused(
    session, make, mail, client_record, session_maker
):
    client_record.email = "ok@example.com; ap@example.com"
    await session.commit()
    mail.refuse = {"ap@example.com"}
    draft = await make()

    result = await send_invoice_email(session, draft.id)

    assert result["success"] is True
    assert (result["recipient"], result["refused"]) == ("ok@example.com", ["ap@example.com"])
    invoice, _, events = await _reload(session_maker, draft.id)
    assert invoice.status == "sent"
    (emailed,) = [event for event in events if event["type"] == "emailed"]
    assert emailed["detail"]["recipient"] == "ok@example.com"
    assert emailed["detail"]["refused"] == ["ap@example.com"]


async def test_a_partly_refused_reminder_says_so_too(session, make, mail, client_record):
    client_record.email = "ok@example.com, ap@example.com"
    await session.commit()
    mail.refuse = {"ap@example.com"}
    late = await make(late=8)
    result = await send_reminder_now(session, late.id)
    assert result["refused"] == ["ap@example.com"]
    event = (await list_events(session, late.id))[0]
    assert event["type"] == "reminder_sent"
    assert event["detail"]["refused"] == ["ap@example.com"]


async def test_a_failed_reminder_records_which_due_date_it_was_about(
    session, make, mail, client_record
):
    mail.refuse = {client_record.email}
    late = await make(late=8)
    await send_reminder_now(session, late.id)
    await send_invoice_email(session, late.id)
    invoice_email, reminder = (await list_events(session, late.id))[:2]
    assert reminder["type"] == invoice_email["type"] == "email_failed"
    assert reminder["detail"]["due_date"] == late.due_date.isoformat()
    assert "due_date" not in invoice_email["detail"]


class TestMarkedSentByHand:
    """An invoice handed over in person has no email to date it by."""

    async def test_offsets_past_when_it_was_marked_are_skipped(self, session, make, mail):
        await make(late=5, status="sent")
        assert await send_due_reminders(session) == []
        later = await business_today(session) + timedelta(days=2)
        (result,) = await send_due_reminders(session, today=later)
        assert result["offset"] == 7

    @pytest.mark.parametrize("marked_on_record", [True, False])
    async def test_undoing_a_payment_does_not_restart_the_clock(
        self, session, make, mail, marked_on_record
    ):
        """That also ends in "sent", and must not stop an old debt from being chased.

        An invoice from before the history was kept has that event and no other.
        """
        late = await make(late=5, status="sent")
        events = InvoiceEvent.invoice_id == late.id
        await session.execute(
            update(InvoiceEvent).where(events).values(created_at=utc_now() - timedelta(days=30))
            if marked_on_record
            else delete(InvoiceEvent).where(events)
        )
        await session.commit()
        await InvoiceService.update_invoice(session, late.id, status="paid")
        await InvoiceService.update_invoice(session, late.id, status="sent")
        (result,) = await send_due_reminders(session)
        assert result["offset"] == 1


class TestShutdown:
    """Stopping the app cancels the jobs, but not the thread that is sending."""

    @pytest.fixture
    def app(self, monkeypatch, tmp_path):
        """The real lifespan and scheduler; only the reminder job runs, once an hour begins."""
        from contextlib import asynccontextmanager
        from unittest.mock import AsyncMock

        @asynccontextmanager
        async def no_mcp():
            yield

        async def idle():
            pass

        for name in ("ensure_database_schema", "_rebuild_search_indexes", "close_db"):
            monkeypatch.setattr(app_runtime, name, AsyncMock())
        monkeypatch.setattr(app_runtime, "streamable_http_lifespan", no_mcp)
        monkeypatch.setattr(app_runtime, "_acquire_scheduler_lock", object)
        monkeypatch.setattr(app_runtime, "settings", SimpleNamespace(data_dir=tmp_path, port=0))
        for name in ("_overdue_check_job", "_recurring_invoice_job", "_backup_catch_up_job"):
            monkeypatch.setattr(app_runtime, name, idle)
        monkeypatch.setattr(app_runtime, "_last_reminder_sweep", None)
        return SimpleNamespace(
            state=SimpleNamespace(restore_in_progress=False, jobs={}, scheduler_active=False)
        )

    async def _stop_during_a_send(self, app, mail):
        """Start the app, stop it once the mail server has the message, and time that."""
        async with asyncio.timeout(10):
            async with app_runtime.lifespan(app):
                while not mail.received:
                    await asyncio.sleep(0.01)
                started = time.monotonic()
            return time.monotonic() - started

    @pytest.mark.parametrize("hourly", [False, True])
    async def test_a_finished_delivery_is_recorded(
        self, session, make, mail, app, session_maker, monkeypatch, hourly
    ):
        """At startup, and from the hourly loops, which are all cancelled together."""
        late, other = await make(late=8), await make(late=8)
        await session.commit()
        monkeypatch.setattr("invoice_machine.service.reminders.business_now", _at_noon)
        if hourly:
            job, calls = app_runtime._payment_reminder_job, []

            async def second_time_only():
                calls.append(1)
                if len(calls) == 2:
                    await job()

            monkeypatch.setattr(app_runtime, "_payment_reminder_job", second_time_only)
            waits = iter([0.01] * 4)
            monkeypatch.setattr(app_runtime, "_seconds_until_next_hour", lambda: next(waits, 999))
        mail.after_data = "late"

        await self._stop_during_a_send(app, mail)

        invoice, _, events = await _reload(session_maker, late.id)
        assert invoice.reminders_sent_list == [-3, 1, 7]
        assert events[0]["type"] == "reminder_sent"
        # Finishing one send is not a licence to work through the rest of the list.
        assert len(mail.received) == 1

        mail.after_data = "ok"
        async with session_maker() as after_restart:
            (result,) = await send_due_reminders(after_restart)
        assert result["invoice_id"] == other.id

    async def test_the_wait_is_bounded_and_the_send_is_not_repeated(
        self, session, make, mail, app, session_maker, monkeypatch
    ):
        monkeypatch.setattr(shutdown, "FINISH_SECONDS", 0.3)
        monkeypatch.setattr("invoice_machine.service.reminders.business_now", _at_noon)
        monkeypatch.setattr("invoice_machine.email.SMTP_ACCEPT_TIMEOUT_SECONDS", 5)
        late = await make(late=8)
        await session.commit()
        mail.after_data = "silent"

        assert 0.25 < await self._stop_during_a_send(app, mail) < 2

        invoice, _, events = await _reload(session_maker, late.id)
        assert events[0]["type"] == "email_failed"
        assert events[0]["detail"]["retry"] is False
        assert invoice.reminders_sent_list == [-3, 1, 7]

    async def test_a_scheduled_invoice_is_recorded_too(self, session, make, mail, session_maker):
        draft = await make()
        mail.after_data = "late"
        task = asyncio.create_task(send_invoice_email(session, draft.id, source="schedule"))
        while not mail.received:
            await asyncio.sleep(0.01)
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task
        invoice, _, events = await _reload(session_maker, draft.id)
        assert invoice.status == "sent"
        assert "emailed" in [event["type"] for event in events]

    async def test_a_cancelled_mcp_tool_records_its_send_too(self, make, mail, session_maker):
        """anyio cancels a scope again on every turn of the loop, not once."""
        draft = await make()
        mail.after_data = "late"

        async def tool():
            async with session_maker() as own:
                await send_invoice_email(own, draft.id)

        async with anyio.create_task_group() as tools:
            tools.start_soon(tool)
            while not mail.received:
                await asyncio.sleep(0.01)
            tools.cancel_scope.cancel()

        invoice, _, events = await _reload(session_maker, draft.id)
        assert invoice.status == "sent"
        assert "emailed" in [event["type"] for event in events]

    def test_docker_waits_longer_than_the_app_does(self):
        compose = (Path(__file__).parent.parent / "docker-compose.yml").read_text()
        grace = int(re.search(r"stop_grace_period: (\d+)s", compose)[1])
        assert grace > shutdown.FINISH_SECONDS + shutdown.WRAP_UP_SECONDS


def _at_noon(profile):
    """Past the default send hour, whenever the tests run."""
    return utc_now().replace(hour=12)


class TestWhatTheOwnerIsTold:
    @pytest.mark.asyncio
    async def test_generating_from_a_schedule_names_a_refused_address(
        self, session, client_record, mail
    ):
        client_record.email = "ok@example.com, gone@example.com"
        await session.commit()
        mail.refuse = {"gone@example.com"}
        schedule = await RecurringService.create_schedule(
            session,
            client_id=client_record.id,
            name="Retainer",
            frequency="monthly",
            line_items=[{"description": "Retainer", "quantity": 1, "unit_price": "100"}],
            auto_email_enabled=1,
        )
        result = await RecurringService.trigger_schedule(session, schedule.id)

        assert (result["emailed"], result["refused"]) == (True, ["gone@example.com"])
        assert mail.received[0].to == ["ok@example.com"]

    @pytest.mark.asyncio
    async def test_moving_the_due_date_clears_a_failed_reminder(
        self, session, client_record, mail, make
    ):
        """The retry button would otherwise chase an invoice that is not due yet."""
        invoice = await make(late=-2, status="sent")
        mail.refuse = {client_record.email}
        assert (await send_reminder_now(session, invoice.id))["success"] is False
        listed = await needs_attention(session)
        assert [item["kind"] for item in listed["items"]] == ["email_failed"]

        await InvoiceService.update_invoice(
            session, invoice.id, due_date=invoice.due_date + timedelta(days=30)
        )
        assert (await needs_attention(session))["items"] == []
