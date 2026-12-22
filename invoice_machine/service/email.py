"""Invoice email flows shared by the REST API and MCP tools.

Centralizes sending, previews and template settings so the two surfaces cannot
drift: SMTP-enabled check, PDF freshness, delivery, the draft -> sent
transition, and the template length caps all live here.
"""

from __future__ import annotations

import asyncio
import logging

from sqlalchemy import select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import BusinessProfile, Client, Invoice
from invoice_machine.email import (
    DEFAULT_BODY_TEMPLATE,
    DEFAULT_SUBJECT_TEMPLATE,
    TEMPLATE_PLACEHOLDERS,
    EmailService,
    expand_subject,
    expand_template,
)
from invoice_machine.service.common import lock_invoice
from invoice_machine.service.events import EMAIL_FAILED, EMAILED, REMINDER_SENT, record_event
from invoice_machine.service.invoices import InvoiceService, apply_status
from invoice_machine.service.profile import EmailTemplatesUpdate
from invoice_machine.service.stripe_links import ensure_payment_link
from invoice_machine.shutdown import finish_before_cancel
from invoice_machine.utils import utc_now

logger = logging.getLogger(__name__)


async def invoice_recipient(
    session: AsyncSession, invoice: Invoice, explicit: str | None = None
) -> str | None:
    """Who an invoice is emailed to: the caller's address, the client's, the snapshot's.

    The client's current address comes before the one copied onto the invoice. The
    copied name and address are the printed record, but a corrected typo in an email
    address has to reach the invoices already issued.
    """
    if explicit and explicit.strip():
        return explicit.strip()
    live = None
    if invoice.client_id is not None:
        live = await session.scalar(select(Client.email).where(Client.id == invoice.client_id))
    return default_recipient(live, invoice.client_email)


def default_recipient(live_email: str | None, copied_email: str | None) -> str | None:
    """The client's current address, else the one copied onto the invoice."""
    return (live_email or "").strip() or (copied_email or "").strip() or None


@finish_before_cancel
async def send_invoice_email(
    session: AsyncSession,
    invoice_id: int,
    *,
    recipient_email: str | None = None,
    subject: str | None = None,
    body: str | None = None,
    source: str = "manual",
    reminder_offset: int | None = None,
    schedule_id: int | None = None,
) -> dict:
    """Send an invoice's PDF by email and record the outcome in its history.

    Returns a result dict. On failure it includes ``success: False`` and an
    ``error`` message; ``not_found: True`` distinguishes a missing invoice so the
    REST layer can map it to 404. The PDF is (re)generated when missing or stale
    so a changed invoice is never emailed with an out-of-date document, and a
    successful send moves a draft to ``sent``, or ``paid`` when payments already
    cover it (recorded as ``status_updated``).

    ``source`` says who asked: "manual", "schedule" or "reminder". Every failure for
    an existing invoice is recorded here, marked ``event_recorded`` so the caller does
    not record it again. ``schedule_id`` goes with it: the retry job resends from the
    schedule's templates. ``retry: False`` in a failure means the message may have been
    delivered, so nothing may send it again unasked. ``refused`` in a success lists
    addresses the mail server turned down; ``recipient`` then names only the others.
    """
    invoice = await InvoiceService.get_invoice(session, invoice_id)
    if not invoice:
        return {"success": False, "error": f"Invoice {invoice_id} not found", "not_found": True}

    recipient = await invoice_recipient(session, invoice, recipient_email)
    try:
        result = await _deliver(session, invoice, recipient, subject, body)
    except SQLAlchemyError:
        # Nothing can be recorded either, and the caller owns the rollback: doing it
        # here would expire the rows its loop is still holding.
        raise
    except asyncio.CancelledError:
        # The app is stopping, or an MCP client cancelled the tool, and could not wait any
        # longer. The thread sending the message is still running, so record it here or the
        # next start sends it again.
        result = {
            "success": False,
            "error": "Sending was stopped before the mail server answered, so the message may "
            "have been delivered. Check before sending it again.",
            "retry": False,
        }
    except Exception as exc:
        # A render error, say. Recorded like any other failure: a scheduled send has
        # nobody watching for an exception.
        logger.error("Could not email invoice %s: %s", invoice_id, exc, exc_info=True)
        result = {"success": False, "error": str(exc) or type(exc).__name__}

    if not result.get("success"):
        await record_event(
            session,
            invoice_id,
            EMAIL_FAILED,
            error=result.get("error"),
            recipient=recipient,
            source=source,
            schedule_id=schedule_id,
            retry=result.get("retry"),
            # A reminder is about one due date; once that moves, its failure is history.
            due_date=invoice.due_date if source == "reminder" else None,
        )
        await session.commit()
        return {**result, "event_recorded": True}

    # Re-read under the write lock. The send took seconds, and a draft marked paid or
    # cancelled meanwhile must stay that way: moving it to sent would delete the payment.
    await lock_invoice(session, invoice)
    updated_at = invoice.updated_at
    if invoice.status == "draft":
        await apply_status(session, invoice, "sent")
        await session.flush()
        result["status_updated"] = invoice.status
        if invoice.status == "paid":
            # The PDF prints the date it was settled.
            updated_at = invoice.updated_at
    now = utc_now()
    # updated_at is pinned: its onupdate would mark the PDF just sent as stale. Pinned to
    # the value read under the lock, so an edit made during the send still does.
    await session.execute(
        update(Invoice)
        .where(Invoice.id == invoice_id)
        .values(first_sent_at=invoice.first_sent_at or now, updated_at=updated_at)
    )
    await record_event(
        session,
        invoice_id,
        REMINDER_SENT if source == "reminder" else EMAILED,
        created_at=now,
        recipient=result.get("recipient") or recipient,
        refused=result.get("refused"),
        subject=result.get("subject"),
        offset=reminder_offset,
        source=None if source == "manual" else source,
    )
    await session.commit()
    return result


async def _deliver(
    session: AsyncSession,
    invoice: Invoice,
    recipient: str | None,
    subject: str | None,
    body: str | None,
) -> dict:
    """Render what is missing or stale and hand the message to the mail server."""
    # Deferred like every other caller: importing WeasyPrint needs its system libraries.
    from invoice_machine.pdf.generator import store_invoice_pdf

    profile = await BusinessProfile.get_or_create(session)
    if not profile.smtp_enabled:
        return {
            "success": False,
            "error": "SMTP is not enabled. Configure SMTP settings first.",
        }

    # Before the render, so the PDF prints the link too.
    await ensure_payment_link(session, profile, invoice)
    # Never email a stale or missing PDF.
    await store_invoice_pdf(session, invoice)

    return await EmailService(profile).send_invoice(
        invoice, recipient_email=recipient, subject=subject, body=body
    )


def email_templates(profile: BusinessProfile) -> dict:
    """The stored templates, the built-in defaults, and the placeholders they accept."""
    return {
        "email_subject_template": profile.email_subject_template,
        "email_body_template": profile.email_body_template,
        "available_placeholders": list(TEMPLATE_PLACEHOLDERS),
        "default_subject": DEFAULT_SUBJECT_TEMPLATE,
        "default_body": DEFAULT_BODY_TEMPLATE,
    }


async def update_email_templates(
    session: AsyncSession, subject_template: str | None, body_template: str | None
) -> dict:
    """Store the templates; an empty string clears one back to the built-in default."""
    # The REST request caps, raised as a ValidationError (a ValueError) for MCP.
    EmailTemplatesUpdate(email_subject_template=subject_template, email_body_template=body_template)
    profile = await BusinessProfile.get_or_create(session)
    if subject_template is not None:
        profile.email_subject_template = subject_template or None
    if body_template is not None:
        profile.email_body_template = body_template or None
    await session.commit()
    await session.refresh(profile)
    return email_templates(profile)


async def preview_invoice_email(
    session: AsyncSession,
    invoice_id: int,
    subject_template: str | None = None,
    body_template: str | None = None,
    *,
    create_link: bool = False,
) -> dict | None:
    """Expand the given (or stored, or default) templates for an invoice; None if missing.

    ``create_link`` is for a preview that will be sent as shown: the pay link has to
    exist by then or the message goes out without it.
    """
    EmailTemplatesUpdate(email_subject_template=subject_template, email_body_template=body_template)
    invoice = await InvoiceService.get_invoice(session, invoice_id)
    if not invoice:
        return None

    profile = await BusinessProfile.get_or_create(session)
    if create_link:
        await ensure_payment_link(session, profile, invoice)
    if subject_template is None:
        subject_template = profile.email_subject_template or DEFAULT_SUBJECT_TEMPLATE
    if body_template is None:
        body_template = profile.email_body_template or DEFAULT_BODY_TEMPLATE

    return {
        "invoice_id": invoice.id,
        "invoice_number": invoice.invoice_number,
        "recipient_email": await invoice_recipient(session, invoice),
        "subject": expand_subject(subject_template, invoice, profile),
        "body": expand_template(body_template, invoice, profile),
        "subject_template_used": subject_template,
        "body_template_used": body_template,
    }
