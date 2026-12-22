"""The web page behind a client link: an invoice or quote as its client sees it.

Whoever holds the token can read the page, so it shows what the PDF shows and nothing
else about the business. The document's own rules come from the PDF's context, which
keeps the two from disagreeing.
"""

from __future__ import annotations

import re
from datetime import date, datetime

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from invoice_machine.database import BusinessProfile, Invoice
from invoice_machine.service.common import format_currency, is_overdue
from invoice_machine.service.events import record_link_opened
from invoice_machine.service.quote_responses import quote_state, quote_terms
from invoice_machine.service.reminders import business_now, business_zone
from invoice_machine.utils import ensure_utc

DEFAULT_ACCENT = "#16a34a"


async def find_document(session: AsyncSession, token: str) -> Invoice | None:
    """The document behind a client link. Trashed ones are gone, whatever their token."""
    if not token:
        return None
    return await session.scalar(
        select(Invoice).where(Invoice.payment_link_id == token, Invoice.deleted_at.is_(None))
    )


def is_issued(document: Invoice) -> bool:
    """Whether the owner has let the client see this: emailed it, or moved it out of draft."""
    return document.status != "draft" or document.first_sent_at is not None


async def note_link_opened(session: AsyncSession, document: Invoice) -> None:
    """Log that the link was opened, at most once per business day."""
    now = business_now(await BusinessProfile.get(session))
    midnight = now.replace(hour=0, minute=0, second=0, microsecond=0)
    since = ensure_utc(midnight)
    assert since is not None
    await record_link_opened(session, document.id, since)
    await session.commit()


def sender_name(profile: BusinessProfile) -> str:
    return profile.business_name or profile.name


def _long_date(value: date) -> str:
    return f"{value:%B} {value.day}, {value.year}"


def _contrast_with_white(rgb: tuple[float, ...]) -> float:
    linear = [c / 12.92 if c <= 0.04045 else ((c + 0.055) / 1.055) ** 2.4 for c in rgb]
    return 1.05 / (0.2126 * linear[0] + 0.7152 * linear[1] + 0.0722 * linear[2] + 0.05)


def readable_accent(color: str) -> str:
    """The accent colour, darkened until it is legible on white and under white text.

    Owners pick it for headings on paper; a yellow one would make the Pay button blank.
    """
    rgb = tuple(int(color[i : i + 2], 16) / 255 for i in (1, 3, 5))
    while _contrast_with_white(rgb) < 4.5:
        rgb = tuple(channel * 0.96 for channel in rgb)
    return "#" + "".join(f"{round(channel * 255):02x}" for channel in rgb)


def _invoice_status(context: dict, invoice: Invoice, today: date) -> tuple[str, str]:
    """The invoice's standing in words, and the tone to show it in."""
    if context["is_cancelled"]:
        received = (
            f" {format_currency(invoice.amount_paid, invoice.currency_code)} was received."
            if context["amount_paid"] > 0
            else ""
        )
        return f"This invoice was cancelled. No payment is due.{received}", "muted"
    if context["is_settled"]:
        paid_on = context["paid_date"]
        return f"Paid in full on {_long_date(paid_on)}" if paid_on else "Paid in full", "good"
    if invoice.amount_due <= 0:
        return "No payment is due.", "muted"
    due = _long_date(invoice.due_date) if invoice.due_date else ""
    if is_overdue(invoice, today):
        return f"Payment was due {due}" if due else "Payment is overdue", "late"
    return f"Due {due}" if due else "", ""


def _quote_status(state: str, quote: Invoice, answered_on: datetime | None) -> tuple[str, str]:
    """The quote's standing in words, and the tone to show it in."""
    on = f" on {_long_date(answered_on.date())}" if answered_on else ""
    if state == "accepted":
        by = f" by {quote.quote_responded_name}" if quote.quote_responded_name else ""
        return f"Accepted{by}{on}", "good"
    if state == "declined":
        return f"Declined{on}", "muted"
    if state == "cancelled":
        return "This quote was cancelled.", "muted"
    if state == "converted":
        return "This quote has been invoiced.", "muted"
    until = _long_date(quote.due_date) if quote.due_date else ""
    if state == "expired":
        return f"This quote expired. It was valid until {until}.", "late"
    return f"Valid until {until}" if until else "", ""


def _notice(result: str | None, document: Invoice, sender: str, state: str | None) -> str | None:
    """The message for the step the client has just come from, if it still holds."""
    owed = document.amount_due > 0 and document.status != "cancelled"
    due = format_currency(document.amount_due, document.currency_code)
    if document.document_type == "quote":
        if result == "answered" and state in ("accepted", "declined"):
            return f"Thank you. {sender} can see your answer."
        if state == "open" and result == "changed":
            return "This quote was updated while you had it open. Please read it again first."
        if state == "open" and result == "name":
            return "Please enter your name to accept this quote."
        return None
    if result == "paid":
        if document.amount_due <= 0:
            return f"Thank you. Your payment to {sender} was received."
        # Stripe redirects here before its webhook arrives, and a bank debit can take
        # days or fail.
        return f"Thank you. Your payment was submitted. {sender} will confirm once it clears."
    if result == "cancelled" and owed:
        return f"Payment was cancelled. {due} is still due."
    if result == "unavailable":
        return (
            f"Online payment is unavailable right now. Please try again later or contact {sender}."
        )
    return None


async def render_document(
    session: AsyncSession, document: Invoice, *, result: str | None = None
) -> str:
    """The page for an issued document. ``result`` names the step the client came from."""
    # Deferred like every other caller: importing WeasyPrint needs its system libraries.
    from invoice_machine.pdf.generator import document_context, env, get_logo_data_uri

    profile = await BusinessProfile.get_or_create(session)
    today = business_now(profile).date()
    logo = await run_in_threadpool(get_logo_data_uri, profile)
    context = document_context(profile, document, document.items, logo)
    sender = sender_name(profile)

    state = None
    if document.document_type == "quote":
        state = quote_state(document, today)
        answered_at = ensure_utc(document.quote_responded_at)
        answered_on = answered_at.astimezone(business_zone(profile)) if answered_at else None
        status, tone = _quote_status(state, document, answered_on)
    else:
        status, tone = _invoice_status(context, document, today)

    accent = profile.accent_color or DEFAULT_ACCENT
    if not re.fullmatch("#[0-9a-fA-F]{6}", accent):
        accent = DEFAULT_ACCENT
    return env.get_template("client_page.html").render(
        **context,
        path=f"/pay/{document.payment_link_id}",
        sender=sender,
        accent=accent,
        accent_text=readable_accent(accent),
        status=status,
        tone=tone,
        notice=_notice(result, document, sender, state),
        # Back from Stripe the balance may not have caught up yet, and a button here
        # would invite a second payment.
        can_pay=context["pays_online"] and result != "paid",
        can_respond=state == "open",
        terms=await quote_terms(session, document),
        name_missing=result == "name",
    )


def render_message(title: str, message: str) -> str:
    """A page with nothing to show but a message."""
    from invoice_machine.pdf.generator import env

    return env.get_template("client_page.html").render(
        accent=DEFAULT_ACCENT,
        accent_text=readable_accent(DEFAULT_ACCENT),
        message_title=title,
        message=message,
    )
