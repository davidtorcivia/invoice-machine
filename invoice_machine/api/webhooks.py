"""Inbound provider webhooks.

These endpoints are intentionally unauthenticated in the app's own terms —
Stripe cannot present a session cookie or a bot API key — so authenticity rests
entirely on the provider's request signature. Nothing here trusts the request
body until that signature verifies.
"""

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import BusinessProfile, Invoice, Payment, get_session
from invoice_machine.rate_limit import limiter
from invoice_machine.service.events import record_unrecorded_payment
from invoice_machine.service.payments import PaymentService

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/webhooks", tags=["webhooks"])

# Refuse oversized bodies before hashing them.
MAX_WEBHOOK_BODY_BYTES = 512 * 1024


async def _verify_stripe_event(request: Request, session: AsyncSession) -> dict:
    """Return the Stripe event once its signature verifies, else raise HTTPException."""
    from invoice_machine.service.stripe_links import (
        get_stripe_webhook_secret,
        verify_webhook_signature,
    )

    profile = await BusinessProfile.get(session)
    if not profile or not profile.payments_enabled:
        raise HTTPException(status_code=404, detail="Payments are not enabled")

    webhook_secret = get_stripe_webhook_secret(profile)
    if not webhook_secret:
        logger.error("Stripe webhook received but no signing secret is configured")
        raise HTTPException(status_code=503, detail="Webhook signing secret is not configured")

    raw_body = await request.body()
    if len(raw_body) > MAX_WEBHOOK_BODY_BYTES:
        raise HTTPException(status_code=413, detail="Webhook payload too large")

    try:
        return verify_webhook_signature(
            raw_body, request.headers.get("Stripe-Signature"), webhook_secret
        )
    except ValueError as exc:
        # Deliberately terse: a detailed reason helps an attacker probe the
        # verification logic. The real reason is logged server-side.
        logger.warning("Rejected Stripe webhook: %s", exc)
        raise HTTPException(status_code=400, detail="Invalid signature")


async def _note_unrecorded(
    session: AsyncSession, details: dict, reason: str, *, reply: str, invoice_exists: bool = True
) -> dict:
    """Tell the owner about money the ledger could not take, and build the reply.

    A 200 on purpose: the money moved and a retry would fail identically. So this is the
    only chance to leave a trace the owner can see, in Activity and Needs attention.
    """
    logger.error(
        "Stripe payment of %s for invoice %s (%s) not recorded: %s",
        details["amount"],
        details["invoice_id"],
        details["external_id"],
        reason,
    )
    if invoice_exists:
        await record_unrecorded_payment(
            session,
            details["invoice_id"],
            amount=details["amount"],
            currency_code=details["currency_code"],
            session_id=details["external_id"],
            reason=reason,
        )
        await session.commit()
    return {"received": True, "handled": False, "reason": reply}


async def _record_stripe_payment(session: AsyncSession, details: dict) -> dict:
    """Record the payment an actionable event describes, returning the webhook reply."""
    from invoice_machine.service.stripe_links import event_payment_date

    # Idempotency: Stripe retries until it gets a 2xx and can send two events for one
    # checkout. New rows are keyed by checkout session, so the unique (provider,
    # external_id) index stops two events arriving at once. Rows from before that
    # hold the event id there and the session id in reference.
    matches = [Payment.external_id.in_([details["external_id"], details["event_id"]])]
    if details["session_id"]:
        matches.append(Payment.reference == details["session_id"])
    existing = await session.execute(
        select(Payment.id).where(Payment.provider == "stripe", or_(*matches)).limit(1)
    )
    if existing.first() is not None:
        return {"received": True, "handled": True, "duplicate": True}

    invoice = await session.get(Invoice, details["invoice_id"])
    if invoice is not None and (invoice.currency_code or "").upper() != details["currency_code"]:
        return await _note_unrecorded(
            session,
            details,
            f"paid in {details['currency_code']} but the invoice is in {invoice.currency_code}",
            reply="currency mismatch",
        )

    try:
        payment = await PaymentService.record_payment(
            session,
            details["invoice_id"],
            amount=details["amount"],
            payment_date=event_payment_date(details["created"], await BusinessProfile.get(session)),
            method="stripe",
            reference=details.get("session_id"),
            provider="stripe",
            external_id=details["external_id"],
            # The customer really did pay this; never reject it for exceeding the
            # balance (e.g. the invoice was edited after the link was sent).
            allow_overpayment=True,
        )
    except ValueError as exc:
        await session.rollback()
        # Read again: the refusal may be for a change made since the read above.
        invoice = await session.get(Invoice, details["invoice_id"])
        cancelled = invoice is not None and invoice.status == "cancelled"
        return await _note_unrecorded(
            session,
            details,
            "the invoice was cancelled" if cancelled else str(exc),
            reply="could not record payment",
            invoice_exists=invoice is not None,
        )

    if payment is None:
        in_trash = invoice is not None
        return await _note_unrecorded(
            session,
            details,
            "the invoice was in the trash" if in_trash else "no such invoice",
            reply="invoice not found",
            invoice_exists=in_trash,
        )

    logger.info(
        "Recorded Stripe payment of %s for invoice %s",
        details["amount"],
        details["invoice_id"],
    )
    return {"received": True, "handled": True, "payment_id": payment.id}


@router.post("/stripe")
@limiter.limit("120/minute")
async def stripe_webhook(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Record payments completed through a Stripe Checkout Session.

    Always returns 2xx for events that verify but that this app does not act on —
    a non-2xx tells Stripe to retry, and retrying an event we intend to ignore
    accomplishes nothing.
    """
    from invoice_machine.service.stripe_links import extract_payment_from_event

    event = await _verify_stripe_event(request, session)
    details = extract_payment_from_event(event)
    if details is None:
        return {"received": True, "handled": False, "reason": "event not actionable"}
    return await _record_stripe_payment(session, details)
