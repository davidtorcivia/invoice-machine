"""Recurring schedule service operations."""

import json
import logging
from datetime import date, datetime, timedelta
from decimal import Decimal

from dateutil.relativedelta import relativedelta
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import (
    BusinessProfile,
    Client,
    Invoice,
    InvoiceEvent,
    RecurringSchedule,
)
from invoice_machine.service.common import (
    normalize_currency_code,
    normalize_line_items,
    resolve_currency,
    run_per_row,
    validate_document_fields,
)
from invoice_machine.service.events import EMAIL_FAILED, EMAILED, list_events, record_event
from invoice_machine.service.reminders import business_today
from invoice_machine.utils import ensure_utc, utc_now

logger = logging.getLogger(__name__)

VALID_RECURRING_FREQUENCIES = ("daily", "weekly", "monthly", "quarterly", "yearly")


def _replace_with_valid_day(target_date: date, schedule_day: int) -> date:
    """Clamp a schedule day to the last valid day in the target month."""
    last_day = ((target_date.replace(day=1) + relativedelta(months=1)) - timedelta(days=1)).day
    return target_date.replace(day=min(schedule_day, last_day))


def _align_to_quarter_month(target_date: date, quarter_month: int, schedule_day: int) -> date:
    """Move a date to the configured month within its calendar quarter.

    ``quarter_month`` is 1-3 (1st/2nd/3rd month of the quarter), so a quarterly
    schedule set to the "2nd month" always bills in Feb/May/Aug/Nov regardless of
    which month the schedule happened to be created in.
    """
    offset = min(max(int(quarter_month or 1), 1), 3) - 1
    quarter_start_month = ((target_date.month - 1) // 3) * 3 + 1
    aligned = target_date.replace(day=1, month=quarter_start_month + offset)
    return _replace_with_valid_day(aligned, schedule_day)


def _align_to_year_month(target_date: date, schedule_month: int | None, schedule_day: int) -> date:
    """Move a date to the configured calendar month for a yearly schedule."""
    if schedule_month is None:
        return _replace_with_valid_day(target_date, schedule_day)
    month = min(max(int(schedule_month), 1), 12)
    aligned = target_date.replace(day=1, month=month)
    return _replace_with_valid_day(aligned, schedule_day)


def validate_recurring_schedule(
    frequency: str,
    schedule_day: int,
    payment_terms_days: int | None = None,
    tax_rate: Decimal | None = None,
    schedule_month: int | None = None,
    quarter_month: int | None = None,
) -> None:
    """Validate recurring schedule cadence and financial fields."""
    if frequency not in VALID_RECURRING_FREQUENCIES:
        raise ValueError(f"Invalid frequency. Must be one of: {list(VALID_RECURRING_FREQUENCIES)}")

    if frequency == "weekly" and not (0 <= schedule_day <= 6):
        raise ValueError("For weekly frequency, schedule_day must be 0-6 (Monday-Sunday)")

    if frequency in {"monthly", "quarterly", "yearly"} and not (1 <= schedule_day <= 31):
        raise ValueError("For monthly/quarterly/yearly frequency, schedule_day must be 1-31")

    if schedule_month is not None and not (1 <= schedule_month <= 12):
        raise ValueError("schedule_month must be 1-12")

    if quarter_month is not None and not (1 <= quarter_month <= 3):
        raise ValueError("quarter_month must be 1-3 (which month within the quarter)")

    validate_document_fields(payment_terms_days=payment_terms_days, tax_rate=tax_rate)


# Cap invoices generated for a single schedule in one catch-up run, so a long
# outage (or a misconfigured far-past next_invoice_date) can't flood the system.
_MAX_CATCHUP_PER_SCHEDULE = 366

# Marks an email failure as the schedule's own, so only those are retried.
_EMAIL_SOURCE = "schedule"
_MAX_EMAIL_ATTEMPTS = 5
_EMAIL_RETRY_WINDOW = timedelta(days=7)


def _validated_items(line_items: list) -> list[dict]:
    """Reject bad items at save time rather than on every later generation run."""
    if not line_items:
        raise ValueError("Add at least one line item: the schedule would create empty invoices")
    try:
        return normalize_line_items(line_items)
    except ArithmeticError:  # past Decimal's precision, e.g. a price of 1e30
        raise ValueError("A line item's price or quantity is too large") from None


def _realign_in_period(
    pending: date,
    frequency: str,
    schedule_day: int,
    schedule_month: int | None,
    quarter_month: int,
) -> date:
    """Move a pending date to the new alignment without leaving its week, month, quarter or year."""
    if frequency == "weekly":
        return pending + timedelta(days=schedule_day - pending.weekday())
    if frequency == "monthly":
        return _replace_with_valid_day(pending, schedule_day)
    if frequency == "quarterly":
        return _align_to_quarter_month(pending, quarter_month, schedule_day)
    if frequency == "yearly":
        return _align_to_year_month(pending, schedule_month, schedule_day)
    return pending


async def _last_billed_date(session: AsyncSession, schedule: RecurringSchedule) -> date | None:
    """The last billed period, or for schedules billed before that was stored, the last invoice's date.

    Treating a manually triggered invoice as billed can delay the next invoice, but
    ignoring it could bill the same period twice.
    """
    if schedule.last_period_date is not None:
        return schedule.last_period_date
    if schedule.last_invoice_id is None:
        return None
    invoice = await session.get(Invoice, schedule.last_invoice_id)
    return invoice.issue_date if invoice else None


async def _next_date_for_new_cadence(
    session: AsyncSession,
    schedule: RecurringSchedule,
    frequency: str,
    schedule_day: int,
    schedule_month: int | None,
    quarter_month: int,
) -> date:
    """The next invoice date after a cadence edit, without skipping or repeating a period.

    A schedule that has never billed starts afresh from today. Otherwise a new day or
    month moves the pending date inside its own period, and a new frequency starts
    where billing stood: at the pending date if that was missed, else from today, and
    never on or before the last billed date.
    """
    today = await business_today(session)
    last_billed = await _last_billed_date(session, schedule)
    cadence = (frequency, schedule_day, schedule_month, quarter_month)
    if last_billed is None:
        return RecurringService.initial_next_date(today, *cadence)

    pending = schedule.next_invoice_date
    if frequency == schedule.frequency:
        realigned = _realign_in_period(pending, *cadence)
        return max(realigned, today) if pending >= today else realigned

    # initial_next_date can return the day it is given, except for daily and weekly.
    step = timedelta(days=0 if frequency in ("daily", "weekly") else 1)
    reached = pending - timedelta(days=1) if pending < today else today - step
    return RecurringService.initial_next_date(max(last_billed, reached) + step, *cadence)


def _dump_payment_methods(value: list[str] | str | None) -> str | None:
    """Normalize selected payment method IDs to the stored JSON string."""
    if value is None or isinstance(value, str):
        return value or None
    return json.dumps([str(item) for item in value]) if value else None


async def _advance_schedule(
    session: AsyncSession, schedule_id: int, invoice_id: int, period_date: date
) -> RecurringSchedule:
    """Move the schedule past ``period_date`` and commit it with the new invoice.

    Returns the re-fetched schedule: create_invoice may roll back on a numbering
    retry, which expires the caller's instance.
    """
    schedule = await session.get(RecurringSchedule, schedule_id)
    if schedule is None:
        raise RuntimeError(f"Recurring schedule {schedule_id} disappeared mid-run")

    schedule.last_invoice_id = invoice_id
    schedule.last_period_date = period_date
    schedule.next_invoice_date = RecurringService.calculate_next_date(
        period_date,
        schedule.frequency,
        schedule.schedule_day,
        schedule.schedule_month,
        schedule.quarter_month,
    )
    schedule.updated_at = utc_now()
    # Invoice and schedule advance commit together so a crash
    # cannot regenerate this period.
    await session.commit()
    return schedule


class RecurringService:
    """Service for managing recurring invoice schedules."""

    @staticmethod
    async def create_schedule(
        session: AsyncSession,
        client_id: int,
        name: str,
        frequency: str,
        schedule_day: int | None = None,
        currency_code: str | None = None,
        payment_terms_days: int = 30,
        notes: str | None = None,
        line_items: list | None = None,
        tax_enabled: int | None = None,
        tax_rate: Decimal | None = None,
        tax_name: str | None = None,
        next_invoice_date: date | None = None,
        schedule_month: int | None = None,
        quarter_month: int | None = None,
        use_default_notes: int = 1,
        show_payment_instructions: int = 1,
        selected_payment_methods: list[str] | str | None = None,
        auto_email_enabled: int = 0,
        email_subject_template: str | None = None,
        email_body_template: str | None = None,
    ) -> RecurringSchedule:
        """Create a new recurring schedule.

        Timing left out is read from ``next_invoice_date``: a monthly schedule first
        billed on the 20th must not bill again on the 1st. The currency falls back to
        the client's, then the business default.
        """
        if next_invoice_date is not None:
            if schedule_day is None and frequency != "daily":
                schedule_day = (
                    next_invoice_date.weekday() if frequency == "weekly" else next_invoice_date.day
                )
            if schedule_month is None and frequency == "yearly":
                schedule_month = next_invoice_date.month
            if quarter_month is None and frequency == "quarterly":
                quarter_month = (next_invoice_date.month - 1) % 3 + 1
        schedule_day = 1 if schedule_day is None else schedule_day
        quarter_month = 1 if quarter_month is None else quarter_month

        validate_recurring_schedule(
            frequency,
            schedule_day,
            payment_terms_days=payment_terms_days,
            tax_rate=tax_rate,
            schedule_month=schedule_month,
            quarter_month=quarter_month,
        )

        client = await session.get(Client, client_id)
        if client is None or client.deleted_at is not None:
            raise ValueError(f"Client {client_id} not found")
        currency_code = resolve_currency(currency_code, client, await BusinessProfile.get(session))

        if next_invoice_date is None:
            next_invoice_date = RecurringService.initial_next_date(
                await business_today(session),
                frequency,
                schedule_day,
                schedule_month,
                quarter_month,
            )

        if line_items is not None:
            line_items = _validated_items(line_items)

        schedule = RecurringSchedule(
            client_id=client_id,
            name=name,
            frequency=frequency,
            schedule_day=schedule_day,
            schedule_month=schedule_month,
            quarter_month=quarter_month,
            currency_code=currency_code,
            payment_terms_days=payment_terms_days,
            notes=notes,
            use_default_notes=use_default_notes,
            # default=str so Decimal quantities/prices serialize cleanly.
            line_items=json.dumps(line_items, default=str) if line_items else None,
            show_payment_instructions=show_payment_instructions,
            selected_payment_methods=_dump_payment_methods(selected_payment_methods),
            auto_email_enabled=auto_email_enabled,
            email_subject_template=email_subject_template,
            email_body_template=email_body_template,
            tax_enabled=tax_enabled,
            tax_rate=tax_rate,
            tax_name=tax_name,
            next_invoice_date=next_invoice_date,
        )
        session.add(schedule)
        await session.commit()
        await session.refresh(schedule)
        return schedule

    @staticmethod
    async def get_schedule(session: AsyncSession, schedule_id: int) -> RecurringSchedule | None:
        """Get a recurring schedule by ID."""
        result = await session.execute(
            select(RecurringSchedule).where(RecurringSchedule.id == schedule_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def list_schedules(
        session: AsyncSession,
        client_id: int | None = None,
        active_only: bool = True,
    ) -> list[RecurringSchedule]:
        """List recurring schedules."""
        query = select(RecurringSchedule)
        if client_id:
            query = query.where(RecurringSchedule.client_id == client_id)
        if active_only:
            query = query.where(RecurringSchedule.is_active == 1)

        result = await session.execute(query.order_by(RecurringSchedule.next_invoice_date))
        return list(result.scalars().all())

    # Fields a caller may set. Anything else (id, client_id, timestamps,
    # last_invoice_id) is ignored rather than blindly setattr'd onto the model.
    _UPDATABLE_FIELDS = frozenset(  # noqa: RUF012
        {
            "name",
            "frequency",
            "schedule_day",
            "schedule_month",
            "quarter_month",
            "currency_code",
            "payment_terms_days",
            "notes",
            "use_default_notes",
            "line_items",
            "show_payment_instructions",
            "selected_payment_methods",
            "auto_email_enabled",
            "email_subject_template",
            "email_body_template",
            "tax_enabled",
            "tax_rate",
            "tax_name",
            "is_active",
            "next_invoice_date",
        }
    )

    # Fields that may legitimately be set back to NULL ("inherit the default").
    _NULLABLE_FIELDS = frozenset(  # noqa: RUF012
        {
            "notes",
            "tax_enabled",
            "tax_rate",
            "tax_name",
            "schedule_month",
            "selected_payment_methods",
            "email_subject_template",
            "email_body_template",
        }
    )

    @staticmethod
    async def update_schedule(
        session: AsyncSession, schedule_id: int, **kwargs
    ) -> RecurringSchedule | None:
        """Update a recurring schedule."""
        schedule = await RecurringService.get_schedule(session, schedule_id)
        if not schedule:
            return None

        kwargs = {k: v for k, v in kwargs.items() if k in RecurringService._UPDATABLE_FIELDS}

        if "line_items" in kwargs and kwargs["line_items"] is not None:
            kwargs["line_items"] = json.dumps(_validated_items(kwargs["line_items"]), default=str)
        if "currency_code" in kwargs:
            kwargs["currency_code"] = normalize_currency_code(kwargs["currency_code"])
        if "selected_payment_methods" in kwargs:
            kwargs["selected_payment_methods"] = _dump_payment_methods(
                kwargs["selected_payment_methods"]
            )

        new_frequency = kwargs.get("frequency") or schedule.frequency
        new_schedule_day = kwargs.get("schedule_day")
        if new_schedule_day is None:
            new_schedule_day = schedule.schedule_day
        new_schedule_month = (
            kwargs["schedule_month"] if "schedule_month" in kwargs else schedule.schedule_month
        )
        new_quarter_month = kwargs.get("quarter_month") or schedule.quarter_month or 1
        new_payment_terms_days = kwargs.get("payment_terms_days", schedule.payment_terms_days)
        new_tax_rate = kwargs.get("tax_rate", schedule.tax_rate)

        validate_recurring_schedule(
            new_frequency,
            new_schedule_day,
            payment_terms_days=new_payment_terms_days,
            tax_rate=new_tax_rate,
            schedule_month=new_schedule_month,
            quarter_month=new_quarter_month,
        )

        # Only recompute the next run when the cadence actually CHANGES: the UI
        # submits the whole form on every save, so keying off mere presence would
        # reset next_invoice_date on unrelated edits and skip or duplicate a period.
        cadence_changed = (
            new_frequency != schedule.frequency
            or new_schedule_day != schedule.schedule_day
            or new_schedule_month != schedule.schedule_month
            or new_quarter_month != (schedule.quarter_month or 1)
        )
        if cadence_changed and kwargs.get("next_invoice_date") is None:
            kwargs["next_invoice_date"] = await _next_date_for_new_cadence(
                session,
                schedule,
                new_frequency,
                new_schedule_day,
                new_schedule_month,
                new_quarter_month,
            )

        # The UI's pause/activate toggle resumes through here, not resume_schedule.
        resumed = bool(kwargs.get("is_active")) and not schedule.is_active
        for key, value in kwargs.items():
            if value is None and key not in RecurringService._NULLABLE_FIELDS:
                continue
            setattr(schedule, key, value)
        if resumed:
            RecurringService.skip_missed_periods(schedule, await business_today(session))

        schedule.updated_at = utc_now()
        await session.commit()
        await session.refresh(schedule)
        return schedule

    @staticmethod
    async def delete_schedule(session: AsyncSession, schedule_id: int) -> bool:
        """Delete a recurring schedule."""
        schedule = await RecurringService.get_schedule(session, schedule_id)
        if not schedule:
            return False

        await session.delete(schedule)
        await session.commit()
        return True

    @staticmethod
    async def pause_schedule(session: AsyncSession, schedule_id: int) -> bool:
        """Pause a recurring schedule."""
        schedule = await RecurringService.get_schedule(session, schedule_id)
        if not schedule:
            return False

        schedule.is_active = 0
        schedule.updated_at = utc_now()
        await session.commit()
        return True

    @staticmethod
    async def resume_schedule(session: AsyncSession, schedule_id: int) -> bool:
        """Resume a paused recurring schedule without back-filling the paused periods."""
        schedule = await RecurringService.get_schedule(session, schedule_id)
        if not schedule:
            return False

        if not schedule.is_active:
            RecurringService.skip_missed_periods(schedule, await business_today(session))
        schedule.is_active = 1
        schedule.updated_at = utc_now()
        await session.commit()
        return True

    @staticmethod
    def skip_missed_periods(schedule: RecurringSchedule, today: date) -> None:
        """Advance next_invoice_date along the cadence to the first period on or after today."""
        while schedule.next_invoice_date < today:
            schedule.next_invoice_date = RecurringService.calculate_next_date(
                schedule.next_invoice_date,
                schedule.frequency,
                schedule.schedule_day,
                schedule.schedule_month,
                schedule.quarter_month,
            )

    @staticmethod
    def initial_next_date(
        today: date,
        frequency: str,
        schedule_day: int,
        schedule_month: int | None = None,
        quarter_month: int = 1,
    ) -> date:
        """Compute the first invoice date for a new or rescheduled schedule.

        Uses the current period when its scheduled day hasn't passed yet, otherwise
        the next period — so a monthly schedule created on the 5th with schedule_day
        20 bills *this* month, not next. (daily/weekly already pick the soonest
        upcoming occurrence in ``calculate_next_date``.)
        """
        if frequency == "monthly":
            candidate = _replace_with_valid_day(today, schedule_day)
            if candidate >= today:
                return candidate
        elif frequency == "quarterly":
            candidate = _align_to_quarter_month(today, quarter_month, schedule_day)
            if candidate >= today:
                return candidate
        elif frequency == "yearly":
            candidate = _align_to_year_month(today, schedule_month, schedule_day)
            if candidate >= today:
                return candidate
        return RecurringService.calculate_next_date(
            today, frequency, schedule_day, schedule_month, quarter_month
        )

    @staticmethod
    def calculate_next_date(
        current_date: date,
        frequency: str,
        schedule_day: int,
        schedule_month: int | None = None,
        quarter_month: int = 1,
    ) -> date:
        """Calculate the next invoice date based on frequency.

        ``quarter_month`` (1-3) selects which month of the quarter a quarterly
        schedule bills in; ``schedule_month`` (1-12) selects the month for a
        yearly schedule.
        """
        if frequency == "daily":
            return current_date + timedelta(days=1)
        if frequency == "weekly":
            days_ahead = schedule_day - current_date.weekday()
            if days_ahead <= 0:
                days_ahead += 7
            return current_date + timedelta(days=days_ahead)
        if frequency == "monthly":
            return _replace_with_valid_day(current_date + relativedelta(months=1), schedule_day)
        if frequency == "quarterly":
            return _align_to_quarter_month(
                current_date + relativedelta(months=3), quarter_month, schedule_day
            )
        if frequency == "yearly":
            return _align_to_year_month(
                current_date + relativedelta(years=1), schedule_month, schedule_day
            )
        raise ValueError(f"Unknown frequency: {frequency}")

    @staticmethod
    async def _create_invoice_from_schedule(
        session: AsyncSession,
        schedule: RecurringSchedule,
        issue_date: date,
    ):
        """Create one invoice from a schedule's template settings."""
        from invoice_machine.service.invoices import InvoiceService

        notes = schedule.notes
        if schedule.use_default_notes:
            profile = await BusinessProfile.get_or_create(session)
            notes = profile.default_notes

        return await InvoiceService.create_invoice(
            session,
            client_id=schedule.client_id,
            issue_date=issue_date,
            currency_code=schedule.currency_code,
            payment_terms_days=schedule.payment_terms_days,
            notes=notes,
            items=schedule.line_items_list,
            tax_enabled=schedule.tax_enabled,
            tax_rate=schedule.tax_rate,
            tax_name=schedule.tax_name,
            show_payment_instructions=bool(schedule.show_payment_instructions),
            selected_payment_methods=schedule.selected_payment_methods,
            schedule_id=schedule.id,
            from_stored=True,
            commit=False,
        )

    @staticmethod
    async def _auto_email_invoice(
        session: AsyncSession, schedule: RecurringSchedule, invoice_id: int
    ) -> dict | None:
        """Email a generated invoice when the schedule opts in.

        A delivery failure is recorded on the invoice and reported but never aborts
        generation: the invoice itself is already committed. A failure may roll back,
        which expires ``schedule``, so callers must re-fetch it before reading it.
        """
        if not schedule.auto_email_enabled:
            return None

        from invoice_machine.email import expand_subject, expand_template
        from invoice_machine.service.email import send_invoice_email
        from invoice_machine.service.stripe_links import ensure_payment_link

        schedule_id = schedule.id
        subject = schedule.email_subject_template
        body = schedule.email_body_template
        # Resending cannot fix an empty invoice, and would send the owner's half-filled draft.
        retry = True
        try:
            invoice = await session.get(Invoice, invoice_id)
            if invoice is None:
                raise ValueError(f"Invoice {invoice_id} not found")
            if not invoice.items:
                retry = False
                raise ValueError(
                    "The schedule has no line items, so its empty invoice was not emailed"
                )
            profile = await BusinessProfile.get_or_create(session)
            # send_invoice_email takes final text: it only expands the profile's templates.
            # The link has to exist first or {payment_link} goes out blank.
            await ensure_payment_link(session, profile, invoice)
            result = await send_invoice_email(
                session,
                invoice_id,
                subject=expand_subject(subject, invoice, profile) if subject else None,
                body=expand_template(body, invoice, profile) if body else None,
                source=_EMAIL_SOURCE,
                schedule_id=schedule_id,
            )
        except Exception as exc:
            await session.rollback()
            logger.error(
                "Auto-email for recurring schedule %s failed: %s", schedule_id, exc, exc_info=True
            )
            result = {"success": False, "error": str(exc) or type(exc).__name__}

        if not result.get("success") and not result.get("event_recorded"):
            try:
                await record_event(
                    session,
                    invoice_id,
                    EMAIL_FAILED,
                    error=result.get("error"),
                    source=_EMAIL_SOURCE,
                    schedule_id=schedule_id,
                    retry=None if retry else False,
                )
                await session.commit()
            except Exception:
                await session.rollback()
                logger.exception("Could not record the failed email for invoice %s", invoice_id)
        return result

    @staticmethod
    async def process_due_schedules(session: AsyncSession) -> list[dict]:
        """Process all schedules due today or earlier and create invoices.

        For each due schedule this generates one invoice per *missed period*
        (catch-up), dating each invoice on its own period date and advancing the
        schedule from the period date (not "today") so the cadence never drifts.
        next_invoice_date is advanced and committed after each invoice, so a
        crash mid-run cannot regenerate already-billed periods.
        """
        today = await business_today(session)
        result = await session.execute(
            select(RecurringSchedule.id)
            .join(Client, RecurringSchedule.client_id == Client.id)
            .where(
                RecurringSchedule.is_active == 1,
                RecurringSchedule.next_invoice_date <= today,
                Client.deleted_at.is_(None),
            )
        )
        due_ids = list(result.scalars().all())

        results = []
        # Set before the risky part so the error path can report the schedule.
        pending: dict = {}

        async def generate_for(schedule: RecurringSchedule) -> None:
            schedule_id = schedule.id
            schedule_name = schedule.name
            pending.update(name=schedule_name, generated=0)

            while (
                schedule.is_active
                and schedule.client.deleted_at is None
                and schedule.next_invoice_date <= today
                and pending["generated"] < _MAX_CATCHUP_PER_SCHEDULE
            ):
                period_date = schedule.next_invoice_date
                invoice = await RecurringService._create_invoice_from_schedule(
                    session, schedule, period_date
                )
                schedule = await _advance_schedule(session, schedule_id, invoice.id, period_date)
                pending["generated"] += 1

                entry = {
                    "schedule_id": schedule_id,
                    "schedule_name": schedule_name,
                    "invoice_id": invoice.id,
                    "invoice_number": invoice.invoice_number,
                    "issue_date": period_date.isoformat(),
                    "success": True,
                }
                email_result = await RecurringService._auto_email_invoice(
                    session, schedule, invoice.id
                )
                if email_result is not None:
                    entry["emailed"] = bool(email_result.get("success"))
                    if email_result.get("refused"):
                        entry["refused"] = email_result["refused"]
                    if not email_result.get("success"):
                        entry["email_error"] = email_result.get("error")
                results.append(entry)

                # From the database, not the session: sending takes seconds, and the
                # owner may have paused, edited or triggered the schedule meanwhile.
                refreshed = await session.get(
                    RecurringSchedule, schedule_id, populate_existing=True
                )
                if refreshed is None:
                    return
                schedule = refreshed

            if (
                schedule.is_active
                and pending["generated"] >= _MAX_CATCHUP_PER_SCHEDULE
                and schedule.next_invoice_date <= today
            ):
                logger.warning(
                    "Recurring schedule %s (%s) hit the %s-invoice catch-up cap; "
                    "remaining periods will generate on the next run.",
                    schedule_id,
                    schedule_name,
                    _MAX_CATCHUP_PER_SCHEDULE,
                )

        async def record_failure(schedule_id: int, exc: Exception) -> None:
            generated = pending.get("generated", 0)
            logger.error(
                "Recurring schedule %s failed after generating %s invoice(s): %s",
                schedule_id,
                generated,
                exc,
                exc_info=True,
            )
            results.append(
                {
                    "schedule_id": schedule_id,
                    "schedule_name": pending.get("name"),
                    "invoices_generated": generated,
                    "success": False,
                    "error": str(exc),
                }
            )

        await run_per_row(session, RecurringSchedule, due_ids, generate_for, record_failure)

        return results

    @staticmethod
    async def trigger_schedule(session: AsyncSession, schedule_id: int) -> dict:
        """Manually trigger a schedule to create an invoice now."""
        schedule = await RecurringService.get_schedule(session, schedule_id)
        if not schedule:
            return {"success": False, "error": "Schedule not found"}

        today = await business_today(session)
        try:
            invoice = await RecurringService._create_invoice_from_schedule(session, schedule, today)

            # A numbering retry inside create_invoice rolls back and expires the instance.
            schedule = await session.get(RecurringSchedule, schedule_id)
            if schedule is None:
                raise ValueError("Schedule not found")
            schedule.last_invoice_id = invoice.id
            # Advance only if this manual run covers the pending period; otherwise
            # an ad-hoc invoice would silently cancel the next scheduled billing.
            if schedule.next_invoice_date <= today:
                schedule.last_period_date = schedule.next_invoice_date
                schedule.next_invoice_date = RecurringService.calculate_next_date(
                    schedule.next_invoice_date,
                    schedule.frequency,
                    schedule.schedule_day,
                    schedule.schedule_month,
                    schedule.quarter_month,
                )
            schedule.updated_at = utc_now()
            await session.commit()

            result = {
                "success": True,
                "invoice_id": invoice.id,
                "invoice_number": invoice.invoice_number,
                "next_invoice_date": schedule.next_invoice_date.isoformat(),
            }
            email_result = await RecurringService._auto_email_invoice(session, schedule, invoice.id)
            if email_result is not None:
                result["emailed"] = bool(email_result.get("success"))
                if email_result.get("refused"):
                    result["refused"] = email_result["refused"]
                if not email_result.get("success"):
                    result["email_error"] = email_result.get("error")
            return result
        except Exception as exc:
            # Leave the session usable for the caller / next request.
            await session.rollback()
            logger.error(
                "Manual trigger of schedule %s failed: %s", schedule_id, exc, exc_info=True
            )
            if isinstance(exc, ValueError):
                return {"success": False, "error": str(exc)}
            return {
                "success": False,
                "error": "The invoice could not be created. Try again; the server log has the details.",
            }


async def retry_failed_auto_emails(session: AsyncSession) -> list[dict]:
    """Resend scheduled invoices whose automatic email failed. Never raises.

    Without this, one mail server outage at generation time leaves that month's
    invoices as unsent drafts, which overdue marking and reminders both ignore.
    """
    results: list[dict] = []

    async def resend(invoice: Invoice) -> None:
        invoice_id, invoice_number = invoice.id, invoice.invoice_number
        emails = [
            event
            for event in await list_events(session, invoice_id)
            if event["type"] in (EMAILED, EMAIL_FAILED)
        ]
        latest = emails[0]
        detail = latest["detail"]
        # Any later send, or attempt by hand, means the owner has taken over.
        if latest["type"] != EMAIL_FAILED or detail.get("source") != _EMAIL_SOURCE:
            return
        attempts = sum(event["detail"].get("source") == _EMAIL_SOURCE for event in emails)
        if detail.get("retry") is False or attempts >= _MAX_EMAIL_ATTEMPTS:
            return
        # Edited since: the owner is working on it, and an hourly job must not send a
        # half-finished invoice. Retry in Needs attention still does.
        edited_at = ensure_utc(invoice.updated_at)
        failed_at = ensure_utc(datetime.fromisoformat(latest["created_at"]))
        if edited_at and failed_at and edited_at > failed_at:
            return

        schedule = await session.get(RecurringSchedule, detail.get("schedule_id") or 0)
        # Deleted, or the invoice was moved to a client the schedule was not set up for.
        if schedule is None or schedule.client_id != invoice.client_id:
            return
        if schedule.client.deleted_at is not None:
            return
        # Not an attempt: the owner may take longer to add an address than the attempts last.
        if not (invoice.client_email or schedule.client.email or "").strip():
            return

        result = await RecurringService._auto_email_invoice(session, schedule, invoice_id)
        if result is None:
            return
        results.append(
            {
                "invoice_id": invoice_id,
                "invoice_number": invoice_number,
                "attempt": attempts + 1,
                "success": bool(result.get("success")),
                **({"error": result["error"]} if result.get("error") else {}),
            }
        )

    async def record_failure(invoice_id: int, exc: Exception) -> None:
        logger.error("Retrying the email for invoice %s failed: %s", invoice_id, exc, exc_info=True)
        results.append({"invoice_id": invoice_id, "success": False, "error": str(exc)})

    try:
        profile = await BusinessProfile.get(session)
        if profile is None or not profile.smtp_enabled:
            return []
        candidates = await session.execute(
            select(Invoice.id)
            .join(InvoiceEvent, InvoiceEvent.invoice_id == Invoice.id)
            .where(
                Invoice.status == "draft",
                Invoice.deleted_at.is_(None),
                InvoiceEvent.type == EMAIL_FAILED,
                InvoiceEvent.created_at >= utc_now() - _EMAIL_RETRY_WINDOW,
            )
            .distinct()
            .order_by(Invoice.id)
        )
        await run_per_row(session, Invoice, list(candidates.scalars()), resend, record_failure)
    except Exception:
        await session.rollback()
        logger.exception("Retrying failed schedule emails stopped early")
    return results
