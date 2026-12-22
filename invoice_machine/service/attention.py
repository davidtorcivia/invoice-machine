"""What needs the owner's attention today, shared by the dashboard, REST and MCP.

A quote or invoice appears at most once, for the reason that matters most: an overdue
invoice whose reminder bounced is a failed email, not two rows to work out.
"""

from __future__ import annotations

from datetime import date, datetime, timedelta
from typing import Any
from zoneinfo import ZoneInfo

from sqlalchemy import (
    ColumnElement,
    Row,
    String,
    and_,
    case,
    func,
    literal,
    or_,
    select,
    type_coerce,
)
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import aliased

from invoice_machine.database import BusinessProfile, Client, Invoice, InvoiceEvent, Payment
from invoice_machine.service.common import (
    amount_due_expr,
    format_currency,
    past_due_expr,
    quantize_money,
)
from invoice_machine.service.email import default_recipient
from invoice_machine.service.events import (
    CREATED,
    EMAIL_FAILED,
    EMAILED,
    PAYMENT_UNRECORDED,
    REMINDER_SENT,
    STATUS_CHANGED,
    event_detail,
)
from invoice_machine.service.reminders import business_now, business_zone
from invoice_machine.utils import ensure_utc, utc_now

DRAFT_AGE_DAYS = 3
QUOTE_WAIT_DAYS = 7
DECLINED_SHOWN_DAYS = 14
UNRECORDED_SHOWN_DAYS = 30

MAX_ITEMS = 100
DEFAULT_ITEMS = 50

_OPEN_STATUSES = ("draft", "sent", "overdue")

# List order. The first three are few, go stale fast, and nothing else would reveal
# them, so a long overdue list must not push them past the cap.
_KIND_ORDER = (
    "payment_unrecorded",
    "email_failed",
    "quote_accepted",
    "overdue",
    "draft",
    "quote_no_response",
    "quote_declined",
)

_Delivery = aliased(InvoiceEvent, name="delivery")
_Unrecorded = aliased(InvoiceEvent, name="unrecorded")


def _unrecorded_payment_ids():
    """Per invoice, the newest event for money the app could not record and nobody settled.

    It is settled once that checkout is recorded after all, or the owner records a
    payment by hand on the invoice afterwards. A later online payment does not settle it:
    then the client has paid twice. A refund happens in Stripe, where the app cannot see
    it, so an event also leaves the list after UNRECORDED_SHOWN_DAYS; Activity keeps it.
    """
    event = aliased(InvoiceEvent, name="unsettled")
    settled = select(Payment.id).where(
        Payment.invoice_id == event.invoice_id,
        or_(
            Payment.external_id == func.json_extract(event.detail, "$.session_id"),
            and_(Payment.provider.is_(None), Payment.created_at >= event.created_at),
        ),
    )
    return (
        select(event.invoice_id, func.max(event.id).label("event_id"))
        .where(
            event.type == PAYMENT_UNRECORDED,
            event.created_at >= utc_now() - timedelta(days=UNRECORDED_SHOWN_DAYS),
            ~settled.exists(),
        )
        .group_by(event.invoice_id)
        .subquery("unsettled_payments")
    )


def _latest_delivery_id():
    """The newest event that says whether the document got out, by email or by hand.

    Marking it as sent counts: an owner who mailed the PDF themselves after a failure
    has dealt with it. Newest first on the (invoice_id, created_at) index, so this
    reads a few entries per document however long the table gets.
    """
    return (
        select(InvoiceEvent.id)
        .where(
            InvoiceEvent.invoice_id == Invoice.id,
            or_(
                InvoiceEvent.type.in_((EMAILED, REMINDER_SENT, EMAIL_FAILED)),
                and_(
                    InvoiceEvent.type == STATUS_CHANGED,
                    func.json_extract(InvoiceEvent.detail, "$.to") == "sent",
                ),
            ),
        )
        .order_by(InvoiceEvent.created_at.desc(), InvoiceEvent.id.desc())
        .limit(1)
        .correlate(Invoice)
        .scalar_subquery()
    )


def _created_by_schedule() -> ColumnElement[bool]:
    return (
        select(InvoiceEvent.id)
        .where(
            InvoiceEvent.invoice_id == Invoice.id,
            InvoiceEvent.type == CREATED,
            func.json_extract(InvoiceEvent.detail, "$.schedule_id").is_not(None),
        )
        .correlate(Invoice)
        .exists()
    )


# When a quote went out. The issue date stands in for quotes sent before that was logged.
_QUOTE_SENT_AT = func.coalesce(_Delivery.created_at, Invoice.first_sent_at, Invoice.issue_date)


def _reminder_still_applies() -> ColumnElement[bool]:
    """False for a failed reminder about a due date the invoice no longer has.

    Retrying it would chase a client for an invoice that is not due.
    """
    chased = type_coerce(func.json_extract(_Delivery.detail, "$.due_date"), String)
    return or_(chased.is_(None), chased.is_not_distinct_from(type_coerce(Invoice.due_date, String)))


def _kind_expr(today: date, by_schedule: ColumnElement[bool]) -> ColumnElement[str | None]:
    """The reason a document needs attention, or NULL. The first match wins."""
    now = utc_now()
    is_quote = Invoice.document_type == "quote"
    unanswered = Invoice.quote_response.is_(None)
    return case(
        (_Unrecorded.id.is_not(None), literal("payment_unrecorded")),
        (and_(is_quote, Invoice.quote_response == "accepted"), literal("quote_accepted")),
        (
            and_(
                is_quote,
                Invoice.quote_response == "declined",
                Invoice.quote_responded_at >= now - timedelta(days=DECLINED_SHOWN_DAYS),
            ),
            literal("quote_declined"),
        ),
        (
            and_(unanswered, _Delivery.type == EMAIL_FAILED, _reminder_still_applies()),
            literal("email_failed"),
        ),
        (
            and_(
                Invoice.document_type == "invoice",
                or_(Invoice.status == "overdue", past_due_expr(today)),
                amount_due_expr() > 0,
            ),
            literal("overdue"),
        ),
        (
            and_(
                unanswered,
                Invoice.status == "draft",
                # A draft dated ahead was prepared early on purpose.
                Invoice.issue_date <= today,
                or_(Invoice.created_at < now - timedelta(days=DRAFT_AGE_DAYS), by_schedule),
            ),
            literal("draft"),
        ),
        (
            and_(
                is_quote,
                unanswered,
                Invoice.status != "draft",
                or_(Invoice.due_date.is_(None), Invoice.due_date >= today),
                _QUOTE_SENT_AT < now - timedelta(days=QUOTE_WAIT_DAYS),
            ),
            literal("quote_no_response"),
        ),
    )


def _attention_query(today: date, limit: int):
    by_schedule = _created_by_schedule()
    kind = _kind_expr(today, by_schedule)
    unsettled = _unrecorded_payment_ids()
    # Oldest first within a kind: for overdue invoices that is the worst first.
    since = case(
        (kind == "payment_unrecorded", _Unrecorded.created_at),
        (kind == "overdue", Invoice.due_date),
        (kind == "draft", Invoice.created_at),
        (kind == "email_failed", _Delivery.created_at),
        (kind == "quote_no_response", _QUOTE_SENT_AT),
        else_=Invoice.quote_responded_at,
    )
    return (
        select(
            kind.label("kind"),
            Invoice.id,
            Invoice.invoice_number,
            Invoice.document_type,
            Invoice.client_id,
            Invoice.client_name,
            Invoice.client_business,
            Invoice.client_email,
            Invoice.currency_code,
            Invoice.total,
            Invoice.amount_paid,
            Invoice.issue_date,
            Invoice.due_date,
            Invoice.created_at,
            Invoice.first_sent_at,
            Invoice.last_reminder_sent_at,
            Invoice.quote_responded_at,
            Invoice.quote_responded_name,
            Invoice.deleted_at,
            Client.email.label("live_email"),
            Client.deleted_at.label("client_deleted_at"),
            _Delivery,
            _Unrecorded,
            by_schedule.label("by_schedule"),
            # Before the limit, so the caller can say how many were left out.
            func.count().over().label("matches"),
        )
        .outerjoin(Client, Client.id == Invoice.client_id)
        .outerjoin(unsettled, unsettled.c.invoice_id == Invoice.id)
        .outerjoin(_Unrecorded, _Unrecorded.id == unsettled.c.event_id)
        .outerjoin(_Delivery, _Delivery.id == _latest_delivery_id())
        .where(
            # Money that arrived matters whatever became of the invoice: cancelled and
            # trashed ones are exactly where it cannot be recorded.
            or_(
                unsettled.c.event_id.is_not(None),
                and_(
                    Invoice.deleted_at.is_(None),
                    Invoice.status.in_(_OPEN_STATUSES),
                    Invoice.converted_to_invoice_id.is_(None),
                ),
            ),
            kind.is_not(None),
        )
        .order_by(
            case({name: rank for rank, name in enumerate(_KIND_ORDER)}, value=kind),
            since.asc().nulls_last(),
            Invoice.id,
        )
        .limit(limit)
    )


def _ago(days: int) -> str:
    if days <= 0:
        return "today"
    return "yesterday" if days == 1 else f"{days} days ago"


def _describe_unrecorded(row: Row[Any], today: date, zone: ZoneInfo) -> dict[str, Any]:
    """An online payment the app could not record; the amounts are what the client paid."""
    detail = event_detail(row.unrecorded)
    received = ensure_utc(row.unrecorded.created_at)
    assert received is not None
    on = received.astimezone(zone).date()
    days = (today - on).days
    amount = quantize_money(detail.get("amount") or 0)
    currency = detail.get("currency_code") or row.currency_code or "USD"
    return {
        "amount": str(amount),
        "amount_formatted": format_currency(amount, currency),
        "currency_code": currency,
        "kind": "payment_unrecorded",
        "action": "open",
        "reason": f"Paid online {_ago(days)} but not recorded: {detail.get('reason')}",
        "date": on.isoformat(),
        "days": max(days, 0),
        # Its page is not found until it is restored, so a link has to go to the trash.
        "in_trash": row.deleted_at is not None,
    }


def _describe(row: Row[Any], today: date, zone: ZoneInfo, recipient: str | None) -> dict[str, Any]:
    """The date the row is about, a plain sentence, and what to do next."""

    def local(moment: datetime) -> date:
        aware = ensure_utc(moment)
        assert aware is not None
        return aware.astimezone(zone).date()

    def ago(day: date) -> str:
        return _ago((today - day).days)

    kind = row.kind
    if kind == "payment_unrecorded":
        return _describe_unrecorded(row, today, zone)
    on: date | None

    if kind == "email_failed":
        detail = event_detail(row.delivery)
        on = local(row.delivery.created_at)
        is_reminder = detail.get("source") == "reminder"
        reason = f"{'Reminder' if is_reminder else 'Email'} failed {ago(on)}"
        if detail.get("error"):
            reason += f": {detail['error']}"
        action = "send_reminder" if is_reminder else "send_email"
        if detail.get("retry") is False:
            # Look before resending: the schedule had nothing to bill, or the mail server
            # went silent after taking the message, which may have been delivered.
            action = "review"
    elif kind == "overdue":
        on = row.due_date
        days_late = (today - on).days if on else 0
        reason = f"{days_late} day{'s' if days_late != 1 else ''} late"
        if days_late <= 0:
            # Set by hand before the due date, or without one.
            reason = "Marked overdue"
        if row.last_reminder_sent_at:
            reason += f", last reminder {ago(local(row.last_reminder_sent_at))}"
        action = "send_reminder"
    elif kind == "draft":
        on = local(row.created_at)
        origin = "Created by a schedule" if row.by_schedule else "Created"
        reason = f"{origin} {ago(on)}, not sent"
        action = "review"
    elif kind == "quote_no_response":
        sent_at = row.delivery.created_at if row.delivery else row.first_sent_at
        sent_on: date = local(sent_at) if sent_at else row.issue_date
        on = sent_on
        # When an older quote was sent was never recorded, so do not claim it.
        reason = f"{'Sent' if sent_at else 'Dated'} {ago(sent_on)}, no answer yet"
        action = "follow_up"
    else:
        on = local(row.quote_responded_at) if row.quote_responded_at else None
        accepted = kind == "quote_accepted"
        reason = "Accepted" if accepted else "Declined"
        if row.quote_responded_name:
            reason += f" by {row.quote_responded_name}"
        if on:
            reason += f" {ago(on)}"
        action = "convert" if accepted else "open"

    if recipient is None and action in ("send_reminder", "send_email", "follow_up"):
        # An invoice without a client record has nowhere to keep an address: open it
        # and type one in when sending.
        has_client = row.client_id is not None and row.client_deleted_at is None
        action = "add_email" if has_client else "open"
        if kind == "overdue":
            kind = "overdue_no_email"
        if kind != "email_failed":
            reason += ", no email address on file"

    return {
        "kind": kind,
        "action": action,
        "reason": reason,
        "date": on.isoformat() if on else None,
        "days": max((today - on).days, 0) if on else None,
    }


async def needs_attention(session: AsyncSession, limit: int = DEFAULT_ITEMS) -> dict[str, Any]:
    """Invoices and quotes to act on, most pressing first.

    ``total`` counts every match, so a list cut at ``limit`` never passes for complete.
    ``amount`` is the balance on an invoice, the total on a quote, and what the client
    paid when the row is about a payment that was not recorded, each in its own currency.
    ``days`` counts from ``date`` in the business's timezone.
    """
    profile = await BusinessProfile.get(session)
    today = business_now(profile).date()
    zone = business_zone(profile)
    limit = max(1, min(int(limit), MAX_ITEMS))

    rows = (await session.execute(_attention_query(today, limit))).all()

    items = []
    for row in rows:
        amount = quantize_money(row.total or 0)
        if row.document_type == "invoice":
            amount = max(amount - quantize_money(row.amount_paid or 0), quantize_money(0))
        currency = row.currency_code or "USD"
        recipient = default_recipient(row.live_email, row.client_email)
        items.append(
            {
                "invoice_id": row.id,
                "invoice_number": row.invoice_number,
                "document_type": row.document_type,
                "client_id": row.client_id,
                "client_name": row.client_business or row.client_name,
                "recipient_email": recipient,
                "amount": str(amount),
                "amount_formatted": format_currency(amount, currency),
                "currency_code": currency,
                **_describe(row, today, zone, recipient),
            }
        )

    return {
        "as_of": today.isoformat(),
        "total": rows[0].matches if rows else 0,
        "items": items,
    }
