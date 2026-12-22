"""An invoice's activity history: what happened to it, and when.

Events are a record for the owner to read. Nothing recomputes money or status from
them; the payments table and the invoice row stay authoritative.
"""

from __future__ import annotations

import json
from datetime import datetime
from decimal import Decimal
from typing import Any

from sqlalchemy import func, insert, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import InvoiceEvent
from invoice_machine.service.common import quantize_money
from invoice_machine.utils import utc_now

CREATED = "created"
EMAILED = "emailed"
REMINDER_SENT = "reminder_sent"
EMAIL_FAILED = "email_failed"
LINK_OPENED = "link_opened"
PAYMENT_RECORDED = "payment_recorded"
PAYMENT_DELETED = "payment_deleted"
PAYMENT_UNRECORDED = "payment_unrecorded"
STATUS_CHANGED = "status_changed"
QUOTE_ACCEPTED = "quote_accepted"
QUOTE_DECLINED = "quote_declined"
QUOTE_RESPONSE_CLEARED = "quote_response_cleared"
CONVERTED = "converted"


async def record_event(
    session: AsyncSession,
    invoice_id: int,
    event_type: str,
    /,
    *,
    created_at: datetime | None = None,
    **detail: Any,
) -> None:
    """Append an event in the caller's transaction; the caller commits.

    A Core INSERT, so the invoice row is untouched: bumping its updated_at would mark
    the PDF stale each time a client opened the link. Positional-only so a detail may
    itself be called invoice_id.
    """
    kept = {key: value for key, value in detail.items() if value is not None}
    await session.execute(
        insert(InvoiceEvent).values(
            invoice_id=invoice_id,
            type=event_type,
            detail=json.dumps(kept, default=str) if kept else None,
            created_at=created_at or utc_now(),
        )
    )


async def record_status_change(
    session: AsyncSession, invoice_id: int, previous: str, status: str
) -> None:
    """Log a move from one status to another; nothing when it did not change."""
    if status != previous:
        # A dict because "from" is a Python keyword.
        detail: dict[str, Any] = {"from": previous, "to": status}
        await record_event(session, invoice_id, STATUS_CHANGED, **detail)


async def record_link_opened(session: AsyncSession, invoice_id: int, since: datetime) -> None:
    """Note that the client link was opened, unless that is already noted after ``since``.

    Mail scanners and link previews open links too, so this is weak evidence that a
    person read anything. One statement, because a preview and the reader can arrive
    together and would both find no earlier entry.
    """
    noted = select(InvoiceEvent.id).where(
        InvoiceEvent.invoice_id == invoice_id,
        InvoiceEvent.type == LINK_OPENED,
        InvoiceEvent.created_at >= since,
    )
    await session.execute(
        insert(InvoiceEvent).from_select(
            ["invoice_id", "type", "created_at"],
            select(
                literal(invoice_id),
                literal(LINK_OPENED),
                literal(utc_now(), InvoiceEvent.created_at.type),
            ).where(~noted.exists()),
        )
    )


async def record_unrecorded_payment(
    session: AsyncSession,
    invoice_id: int,
    *,
    amount: Decimal,
    currency_code: str,
    session_id: str,
    reason: str,
) -> None:
    """Note money a provider took that the ledger could not, once per checkout session.

    One statement, because Stripe redelivers events and can send two at once for one
    checkout. Otherwise the only trace of the money would be a line in the server log.
    """
    detail = {
        "amount": str(quantize_money(amount)),
        "currency_code": currency_code,
        "session_id": session_id,
        "reason": reason,
    }
    noted = select(InvoiceEvent.id).where(
        InvoiceEvent.invoice_id == invoice_id,
        InvoiceEvent.type == PAYMENT_UNRECORDED,
        func.json_extract(InvoiceEvent.detail, "$.session_id") == session_id,
    )
    await session.execute(
        insert(InvoiceEvent).from_select(
            ["invoice_id", "type", "detail", "created_at"],
            select(
                literal(invoice_id),
                literal(PAYMENT_UNRECORDED),
                literal(json.dumps(detail)),
                literal(utc_now(), InvoiceEvent.created_at.type),
            ).where(~noted.exists()),
        )
    )


def event_detail(event: InvoiceEvent) -> dict[str, Any]:
    """The event's detail as a dict; unreadable JSON reads as empty."""
    try:
        parsed = json.loads(event.detail) if event.detail else {}
    except json.JSONDecodeError:
        return {}
    return parsed if isinstance(parsed, dict) else {}


async def list_events(session: AsyncSession, invoice_id: int, limit: int = 200) -> list[dict]:
    """An invoice's history, newest first."""
    rows = (
        await session.execute(
            select(InvoiceEvent)
            .where(InvoiceEvent.invoice_id == invoice_id)
            .order_by(InvoiceEvent.created_at.desc(), InvoiceEvent.id.desc())
            .limit(limit)
        )
    ).scalars()
    return [
        {
            "id": event.id,
            "type": event.type,
            "detail": event_detail(event),
            "created_at": event.created_at.isoformat(),
        }
        for event in rows
    ]
