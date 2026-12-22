"""Automated payment reminders for unpaid invoices.

Reminders fire on configurable day-offsets relative to an invoice's due date
(negative = before due, positive = after). Each offset is recorded on the invoice
once sent, so re-running the sweep — after a restart, a manual trigger, or twice
in one day — can never re-send the same reminder. That holds per due date: moving
the due date restarts the schedule (see invoices._apply_dates_and_number).
"""

from __future__ import annotations

import json
import logging
from datetime import date, datetime
from typing import TYPE_CHECKING

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import BusinessProfile, Invoice, InvoiceEvent
from invoice_machine.service.events import STATUS_CHANGED
from invoice_machine.shutdown import finish_before_cancel
from invoice_machine.utils import ensure_utc, utc_now

if TYPE_CHECKING:
    from zoneinfo import ZoneInfo

logger = logging.getLogger(__name__)

# Sensible starting schedule if reminders are enabled without explicit offsets:
# a courtesy nudge 3 days before, then escalating chases after the due date.
DEFAULT_REMINDER_OFFSETS = (-3, 1, 7, 14)

# Guard rails on configured offsets (roughly a year either side).
MIN_OFFSET = -365
MAX_OFFSET = 365


def validate_timezone(name: str) -> str:
    """Validate an IANA timezone name, returning it unchanged."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    candidate = (name or "UTC").strip() or "UTC"
    try:
        ZoneInfo(candidate)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        raise ValueError(f"Unknown timezone: {candidate}") from None
    return candidate


def business_zone(profile: BusinessProfile | None) -> ZoneInfo:
    """The business's configured timezone."""
    from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

    name = (profile.business_timezone if profile else None) or "UTC"
    try:
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, KeyError):
        # A bad stored value must not stop reminders going out.
        logger.warning("Unknown business timezone %r; falling back to UTC", name)
        return ZoneInfo("UTC")


def business_now(profile: BusinessProfile | None):
    """Current time in the business's configured timezone."""
    return utc_now().astimezone(business_zone(profile))


async def business_today(session: AsyncSession) -> date:
    """Today's date where the business is. Dates on documents and payments use this."""
    return business_now(await BusinessProfile.get(session)).date()


DEFAULT_REMINDER_SUBJECT = "Reminder: {document_type} {invoice_number} ({due_status})"
DEFAULT_REMINDER_BODY = """Dear {client_name},

This is a friendly reminder about {document_type_lower} {invoice_number}, {due_status}.

{payment_summary}

If you have already sent payment, please disregard this message.

Best regards,
{your_name}"""

# Statuses a reminder may be sent for. Drafts were never issued, quotes are not
# owed, cancelled is void, and paid needs no chasing.
REMINDABLE_STATUSES = ("sent", "overdue")


def validate_reminder_offsets(offsets: list[int]) -> list[int]:
    """Validate and normalize a reminder schedule (sorted, de-duplicated)."""
    if len(offsets) > 10:
        raise ValueError("At most 10 reminder offsets are supported")
    normalized = set()
    for raw in offsets:
        try:
            offset = int(raw)
        except (TypeError, ValueError):
            raise ValueError("Reminder offsets must be whole numbers of days") from None
        if not (MIN_OFFSET <= offset <= MAX_OFFSET):
            raise ValueError(f"Reminder offsets must be between {MIN_OFFSET} and {MAX_OFFSET} days")
        normalized.add(offset)
    return sorted(normalized)


def _due_status_text(days_relative: int) -> str:
    """Human phrasing for how far from due the invoice is."""
    if days_relative < 0:
        days = abs(days_relative)
        return f"due in {days} day{'s' if days != 1 else ''}"
    if days_relative == 0:
        return "due today"
    return f"{days_relative} day{'s' if days_relative != 1 else ''} overdue"


def build_reminder_content(
    invoice: Invoice,
    profile: BusinessProfile,
    days_relative: int,
) -> tuple[str, str]:
    """Expand the reminder subject/body templates for an invoice."""
    from invoice_machine.email import expand_subject, expand_template
    from invoice_machine.service.common import format_currency

    subject_template = profile.reminder_subject_template or DEFAULT_REMINDER_SUBJECT
    body_template = profile.reminder_body_template or DEFAULT_REMINDER_BODY

    subject = expand_subject(subject_template, invoice, profile)
    body = expand_template(body_template, invoice, profile)

    # Reminder-only placeholders, applied after the shared invoice expansion.
    extras = {
        "{due_status}": _due_status_text(days_relative),
        "{amount_due}": format_currency(invoice.amount_due, invoice.currency_code),
        "{days_overdue}": str(max(days_relative, 0)),
    }
    for placeholder, value in extras.items():
        subject = subject.replace(placeholder, value)
        body = body.replace(placeholder, value)

    return subject, body


async def _marked_sent_at(session: AsyncSession) -> dict[int, datetime]:
    """When each open invoice the app never emailed was marked sent by hand.

    Only the move out of draft counts. Undoing a payment or moving the due date also
    ends in "sent", and taking that date would stop an old debt from being chased.
    """
    rows = await session.execute(
        select(InvoiceEvent.invoice_id, func.min(InvoiceEvent.created_at))
        .join(Invoice, Invoice.id == InvoiceEvent.invoice_id)
        .where(
            Invoice.status.in_(REMINDABLE_STATUSES),
            Invoice.first_sent_at.is_(None),
            InvoiceEvent.type == STATUS_CHANGED,
            func.json_extract(InvoiceEvent.detail, "$.from") == "draft",
            func.json_extract(InvoiceEvent.detail, "$.to") == "sent",
        )
        .group_by(InvoiceEvent.invoice_id)
    )
    return {invoice_id: marked_at for invoice_id, marked_at in rows}


def _sent_date(
    invoice: Invoice, profile: BusinessProfile | None, marked_sent_at: datetime | None = None
) -> date:
    """The local date the client first got the invoice, or its issue date if unknown."""
    first_sent_at = ensure_utc(invoice.first_sent_at or marked_sent_at)
    if first_sent_at is None:
        return invoice.issue_date
    return first_sent_at.astimezone(business_zone(profile)).date()


def due_offsets_for(
    invoice: Invoice, offsets: list[int], today: date, sent_on: date | None = None
) -> list[int]:
    """Offsets that have come due for this invoice and not yet been sent.

    Every passed-but-unsent offset is returned, newest last. Only the last one is
    actually emailed; the earlier ones are *superseded* and get marked as sent
    without being delivered (see :func:`send_due_reminders`). That matters when
    reminders are switched on for an already-overdue invoice: the client should
    get one current chase, not four at once — and not the stale backlog dripped
    out in reverse over the following days.

    An offset dated on or before ``sent_on`` (the issue date by default) had already
    passed when the client got the invoice, so it is skipped: an invoice due on
    receipt would otherwise be followed by a reminder the same day.
    """
    if not invoice.due_date:
        return []

    already_sent = set(invoice.reminders_sent_list)
    days_relative = (today - invoice.due_date).days
    sent_relative = ((sent_on or invoice.issue_date) - invoice.due_date).days

    return [
        offset
        for offset in offsets
        if offset not in already_sent and sent_relative < offset <= days_relative
    ]


async def _mark_reminders_sent(
    session: AsyncSession, invoice: Invoice, offsets: list[int], today: date, *, delivered: bool
) -> None:
    """Add ``offsets`` to the invoice's sent reminders and commit."""
    from invoice_machine.service.common import lock_invoice

    # A due date moved during the send restarted the reminders. Offsets still ahead of
    # the new date were not covered, or the client would never hear about that date.
    await lock_invoice(session, invoice)
    elapsed = (today - invoice.due_date).days if invoice.due_date else None
    covered = [offset for offset in offsets if elapsed is not None and offset <= elapsed]
    sent = sorted({*invoice.reminders_sent_list, *covered})
    # Core UPDATE with updated_at pinned: the column's onupdate would
    # otherwise mark the invoice stale and force a PDF re-render. Pinned to the
    # column, because an edit made during the send has moved it and must do that.
    await session.execute(
        update(Invoice)
        .where(Invoice.id == invoice.id)
        .values(
            reminders_sent=json.dumps(sent),
            last_reminder_sent_at=utc_now() if delivered else Invoice.last_reminder_sent_at,
            updated_at=Invoice.updated_at,
        )
    )
    await session.commit()
    session.expire(invoice)


# Around both steps: stopped between them, the next start would send it again.
@finish_before_cancel
async def _send_reminder(
    session: AsyncSession,
    invoice: Invoice,
    profile: BusinessProfile,
    today: date,
    *,
    covers: list[int],
    offset: int | None = None,
) -> dict:
    """Email one reminder and, once it is delivered, record the offsets it covers."""
    from invoice_machine.service.email import send_invoice_email
    from invoice_machine.service.stripe_links import ensure_payment_link

    assert invoice.due_date is not None
    # The body is expanded here rather than by the sender, so the link must exist now.
    await ensure_payment_link(session, profile, invoice)
    subject, body = build_reminder_content(invoice, profile, (today - invoice.due_date).days)
    result = await send_invoice_email(
        session,
        invoice.id,
        subject=subject,
        body=body,
        source="reminder",
        reminder_offset=offset,
    )
    delivered = bool(result.get("success"))
    if delivered or result.get("retry") is False:
        # Not after a plain failure, so a transient SMTP error retries tomorrow instead
        # of being silently swallowed. A message that may have been delivered counts
        # as sent here, or the client would get another copy every day.
        await _mark_reminders_sent(session, invoice, covers, today, delivered=delivered)
    return result


async def send_reminder_now(session: AsyncSession, invoice_id: int) -> dict:
    """Chase one invoice on request, whatever the schedule says.

    Returns the same result dict as ``send_invoice_email``. Every offset already
    reached is marked as sent, so the sweep does not chase the client again today.
    """
    invoice = await session.get(Invoice, invoice_id)
    if invoice is None or invoice.deleted_at is not None:
        return {"success": False, "error": f"Invoice {invoice_id} not found", "not_found": True}
    if invoice.document_type != "invoice":
        return {"success": False, "error": "Reminders are for invoices, not quotes."}
    if invoice.amount_due <= 0:
        return {"success": False, "error": "Invoice has no outstanding balance"}
    if invoice.status not in REMINDABLE_STATUSES:
        return {
            "success": False,
            "error": f"Only sent or overdue invoices get reminders; this one is {invoice.status}.",
        }
    if invoice.due_date is None:
        return {"success": False, "error": "Invoice has no due date"}

    profile = await BusinessProfile.get_or_create(session)
    today = business_now(profile).date()
    days_relative = (today - invoice.due_date).days
    offsets = profile.reminder_offsets_list or list(DEFAULT_REMINDER_OFFSETS)
    return await _send_reminder(
        session,
        invoice,
        profile,
        today,
        covers=[offset for offset in offsets if offset <= days_relative],
    )


async def send_due_reminders(session: AsyncSession, today: date | None = None) -> list[dict]:
    """Send every reminder that is due today. Returns one result dict per attempt.

    "Today" is the date in the business's own timezone. Using the UTC date would
    misjudge how overdue an invoice is by a day for anyone far enough from UTC.
    """
    from invoice_machine.service.common import run_per_row
    from invoice_machine.service.email import invoice_recipient

    maybe_profile = await BusinessProfile.get(session)
    today = today or business_now(maybe_profile).date()

    if not maybe_profile or not maybe_profile.reminders_enabled:
        return []
    # Non-optional binding: the nested send/failure handlers close over it.
    profile = maybe_profile
    if not profile.smtp_enabled:
        logger.warning("Payment reminders are enabled but SMTP is not configured; skipping.")
        return []

    offsets = profile.reminder_offsets_list or list(DEFAULT_REMINDER_OFFSETS)

    # Whole rows, kept referenced: run_per_row's session.get then hits the identity
    # map instead of issuing two queries per open invoice.
    candidates = (
        (
            await session.execute(
                select(Invoice).where(
                    Invoice.document_type == "invoice",
                    Invoice.deleted_at.is_(None),
                    Invoice.status.in_(REMINDABLE_STATUSES),
                    Invoice.due_date.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )

    marked_sent_at = await _marked_sent_at(session)

    def due_now(invoice: Invoice) -> list[int]:
        if (
            invoice.deleted_at is not None
            or invoice.status not in REMINDABLE_STATUSES
            or invoice.amount_due <= 0
        ):
            return []
        sent_on = _sent_date(invoice, profile, marked_sent_at.get(invoice.id))
        return due_offsets_for(invoice, offsets, today, sent_on)

    results: list[dict] = []
    # Set before the risky part so the error path can report which reminder failed.
    pending: dict = {}

    async def send_one(invoice: Invoice) -> None:
        pending.clear()
        if not due_now(invoice):
            return
        # The rows were read when the sweep began, which can be minutes ago. The client
        # may have paid since, or been reminded by hand.
        await session.refresh(invoice)
        due_offsets = due_now(invoice)
        if invoice.due_date is None or not due_offsets:
            return
        if not await invoice_recipient(session, invoice):
            return

        # Send only the most recent offset; the earlier ones have been overtaken
        # and are recorded as sent so they cannot fire on later days.
        offset = due_offsets[-1]
        superseded = due_offsets[:-1]
        days_relative = (today - invoice.due_date).days
        invoice_id = invoice.id
        pending.update(invoice_number=invoice.invoice_number, offset=offset)

        result = await _send_reminder(
            session, invoice, profile, today, covers=[offset, *superseded], offset=offset
        )

        results.append(
            {
                "invoice_id": invoice_id,
                "invoice_number": pending["invoice_number"],
                "offset": offset,
                "superseded_offsets": superseded,
                "days_relative": days_relative,
                "recipient": result.get("recipient"),
                "success": bool(result.get("success")),
                **({"error": result["error"]} if result.get("error") else {}),
            }
        )

    async def record_failure(invoice_id: int, exc: Exception) -> None:
        nonlocal profile
        # The rollback expired the profile loaded above; the next reminder needs it.
        # The singleton row cannot vanish, so keep the old object if it comes back
        # empty rather than failing the run from inside the error handler.
        profile = await BusinessProfile.get(session) or profile
        logger.error(
            "Reminder for invoice %s failed: %s", pending.get("invoice_number"), exc, exc_info=True
        )
        results.append(
            {
                "invoice_id": invoice_id,
                "invoice_number": pending.get("invoice_number"),
                "offset": pending.get("offset"),
                "success": False,
                "error": str(exc),
            }
        )

    await run_per_row(
        session, Invoice, [invoice.id for invoice in candidates], send_one, record_failure
    )

    return results
