"""A client's answer to a quote, given on its web page.

It is a dated record of who agreed to what, not a signature. The answer belongs to the
terms it was given for, so changing those withdraws it.
"""

from __future__ import annotations

import hashlib
import json
import logging
from datetime import date
from decimal import Decimal
from typing import Any, cast

from sqlalchemy import select, update
from sqlalchemy.engine import CursorResult
from sqlalchemy.ext.asyncio import AsyncSession

import invoice_machine.database as db
from invoice_machine.config import get_settings
from invoice_machine.database import BusinessProfile, Invoice, InvoiceItem
from invoice_machine.service.common import format_currency
from invoice_machine.service.events import (
    QUOTE_ACCEPTED,
    QUOTE_DECLINED,
    QUOTE_RESPONSE_CLEARED,
    record_event,
)
from invoice_machine.service.reminders import business_today
from invoice_machine.utils import utc_now

logger = logging.getLogger(__name__)

ACCEPTED = "accepted"
DECLINED = "declined"


def quote_state(quote: Invoice, today: date) -> str:
    """Where a quote stands for its client; only "open" can still be answered."""
    if quote.status == "cancelled":
        return "cancelled"
    if quote.quote_response:
        return quote.quote_response
    if quote.converted_to_invoice_id:
        return "converted"
    if quote.due_date is not None and quote.due_date < today:
        return "expired"
    return "open"


def _plain(value: Decimal | None) -> str:
    """A number's value without its scale: 8.250 and 8.25 are the same terms."""
    return str(Decimal(str(value or 0)).normalize())


async def quote_terms(session: AsyncSession, quote: Invoice) -> str | None:
    """A fingerprint of what a quote offers: lines, tax, total and currency.

    None for an invoice. Notes, dates and the order of the lines are left out, so
    changing them does not withdraw an answer.
    """
    if quote.document_type != "quote":
        return None
    items = await session.execute(
        select(
            InvoiceItem.description,
            InvoiceItem.quantity,
            InvoiceItem.unit_type,
            InvoiceItem.unit_price,
            InvoiceItem.total,
        ).where(InvoiceItem.invoice_id == quote.id)
    )
    lines = sorted(
        [row.description, _plain(row.quantity), row.unit_type]
        + [_plain(row.unit_price), _plain(row.total)]
        for row in items
    )
    tax = [quote.tax_name, _plain(quote.tax_rate)] if quote.tax_enabled else None
    terms = [lines, tax, _plain(quote.tax_amount), _plain(quote.total), quote.currency_code]
    return hashlib.sha256(json.dumps(terms).encode()).hexdigest()


async def withdraw_outdated_response(
    session: AsyncSession, quote: Invoice, terms_before: str | None
) -> None:
    """Drop the client's answer when an edit changed the terms, and log that it did.

    Call it after the edit is flushed, when this session holds the write lock: the
    response is read back rather than taken from ``quote``, which may have been loaded
    before the client answered. The caller commits.
    """
    if terms_before is None or await quote_terms(session, quote) == terms_before:
        return
    answer = (
        await session.execute(
            select(Invoice.quote_response, Invoice.quote_responded_name).where(
                Invoice.id == quote.id
            )
        )
    ).one()
    if answer.quote_response is None:
        return
    await session.execute(
        update(Invoice)
        .where(Invoice.id == quote.id)
        .values(quote_response=None, quote_responded_at=None, quote_responded_name=None)
    )
    await record_event(
        session,
        quote.id,
        QUOTE_RESPONSE_CLEARED,
        response=answer.quote_response,
        name=answer.quote_responded_name,
    )


async def record_response(
    session: AsyncSession,
    quote: Invoice,
    response: str,
    seen_terms: str,
    *,
    name: str | None = None,
    reason: str | None = None,
) -> str:
    """Record the client's one answer, accepting or declining the terms they saw.

    Returns "recorded"; "closed" when the quote cannot be answered any more; or
    "changed" when it was edited since the client opened it.
    """
    if quote_state(quote, await business_today(session)) != "open":
        return "closed"

    now = utc_now()
    result = cast(
        CursorResult[Any],
        await session.execute(
            update(Invoice)
            .where(
                Invoice.id == quote.id,
                Invoice.quote_response.is_(None),
                # Cancelling, converting, deleting or redating the quote moves
                # updated_at, so this holds only while the check above still does.
                Invoice.updated_at == quote.updated_at,
            )
            .values(
                quote_response=response,
                quote_responded_at=now,
                quote_responded_name=name,
                # Pinned: nothing the PDF prints has changed.
                updated_at=Invoice.updated_at,
            )
            .execution_options(synchronize_session=False)
        ),
    )
    # Read under the write lock the update took, so no edit can land in between.
    if result.rowcount != 1 or await quote_terms(session, quote) != seen_terms:
        await session.rollback()
        return "changed"
    await record_event(
        session,
        quote.id,
        QUOTE_ACCEPTED if response == ACCEPTED else QUOTE_DECLINED,
        created_at=now,
        name=name,
        reason=reason,
        total=quote.total,
        currency_code=quote.currency_code,
    )
    await session.commit()
    return "recorded"


async def notify_owner(
    quote_id: int, response: str, *, name: str | None = None, reason: str | None = None
) -> None:
    """Email the owner the client's answer. Best effort, run after the client has theirs.

    Opens its own session: the request's is gone by then.
    """
    try:
        async with db.async_session_maker() as session:
            profile = await BusinessProfile.get(session)
            quote = await session.get(Invoice, quote_id)
            if not profile or not quote or not profile.smtp_enabled or not profile.email:
                return
            # On one line: it goes into the subject, where a line break is refused.
            who = " ".join(
                (name or quote.client_business or quote.client_name or "The client").split()
            )
            number = quote.invoice_number
            lines = [
                f"{who} {response} quote {number} "
                f"for {format_currency(quote.total, quote.currency_code)}."
            ]
            if reason:
                lines.append(f"Reason: {reason}")
            if response == ACCEPTED:
                lines.append("When you are ready to bill it, open the quote and convert it.")
            base_url = profile.app_base_url or get_settings().app_base_url or ""
            if base_url:
                lines.append(f"{base_url.rstrip('/')}/invoices/{quote.id}")

            from invoice_machine.email import EmailService

            await EmailService(profile).send_message(
                profile.email, f"Quote {number} {response} by {who}", "\n\n".join(lines)
            )
    except Exception as exc:
        # The answer is already saved and shows on the quote.
        logger.warning("Could not email the owner about quote %s: %s", quote_id, exc)
