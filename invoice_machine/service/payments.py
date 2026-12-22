"""Payment recording and partial-payment bookkeeping.

An invoice's ``amount_paid`` is a denormalized cache of this table. Every mutation
goes through :func:`recalculate_invoice_payments`, which is the single place that
recomputes the cache and drives the paid/unpaid status transition — so the two can
never drift apart.
"""

from __future__ import annotations

from datetime import UTC, date, datetime, time
from decimal import Decimal, InvalidOperation

from sqlalchemy import Date, delete, func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import Invoice, Payment
from invoice_machine.service.common import OWED_STATUSES, lock_invoice, quantize_money
from invoice_machine.service.events import (
    PAYMENT_DELETED,
    PAYMENT_RECORDED,
    record_event,
    record_status_change,
)
from invoice_machine.service.reminders import business_today
from invoice_machine.utils import utc_now

_UNPAYABLE_STATUSES = ("cancelled",)

# The method on the synthetic payment that "Mark as paid" writes for the balance.
MARKED_PAID_METHOD = "system_mark_paid"

# A quote is not a bill: the PDF never prints a balance or pay link for one and
# the UI hides the payments panel, so the service layer must refuse money
# against quotes too — every surface (REST, MCP, webhook) routes through here.
_UNPAYABLE_DOCUMENT_TYPES = ("quote",)


def _coerce_amount(value: Decimal | float | int | str) -> Decimal:
    """Coerce a payment amount to a positive, cent-quantized Decimal."""
    try:
        amount = quantize_money(value)
    except (InvalidOperation, ArithmeticError, ValueError, TypeError):
        raise ValueError("Payment amount must be a number") from None
    if not amount.is_finite():
        raise ValueError("Payment amount must be a finite number")
    if amount <= 0:
        raise ValueError("Payment amount must be greater than 0")
    return amount


def paid_at_for(day: date) -> datetime:
    """Noon UTC keeps the calendar day intact in any business timezone."""
    return datetime.combine(day, time(12), tzinfo=UTC)


async def record_payment_event(
    session: AsyncSession,
    event_type: str,
    payment: Payment,
    *,
    amount: Decimal | None = None,
    remaining: Decimal | None = None,
) -> None:
    """Log a payment being recorded or deleted on its invoice's history.

    ``amount`` and ``remaining`` are for a payment deleted in part: what went, and what
    is left of it.
    """
    await record_event(
        session,
        payment.invoice_id,
        event_type,
        amount=quantize_money(payment.amount) if amount is None else amount,
        currency_code=payment.currency_code,
        payment_date=payment.payment_date,
        method=payment.method,
        remaining=remaining,
    )


async def marked_paid_rows(session: AsyncSession, invoice: Invoice) -> list[Payment]:
    """The synthetic mark-paid payments, newest first."""
    rows = await session.execute(
        select(Payment)
        .where(Payment.invoice_id == invoice.id, Payment.method == MARKED_PAID_METHOD)
        .order_by(Payment.id.desc())
    )
    return list(rows.scalars())


async def lower_marked_paid_rows(session: AsyncSession, invoice: Invoice) -> None:
    """Shrink mark-paid rows until the payments fit the total; real ones are never touched.

    A mark-paid row means "settled in full", so money above the total was never
    received: either the total was lowered, or the real payment turned up afterwards.
    Each cut is logged, because a client who really paid twice shows up nowhere else.
    """
    excess = quantize_money(invoice.amount_paid or 0) - quantize_money(invoice.total or 0)
    if excess <= 0:
        return
    for payment in await marked_paid_rows(session, invoice):
        cut = min(excess, quantize_money(payment.amount))
        remaining = quantize_money(payment.amount) - cut
        await record_payment_event(
            session, PAYMENT_DELETED, payment, amount=cut, remaining=remaining or None
        )
        if remaining:
            payment.amount = remaining
        else:
            await session.execute(delete(Payment).where(Payment.id == payment.id))
        excess -= cut
        if excess <= 0:
            break
    await session.flush()


async def recalculate_invoice_payments(session: AsyncSession, invoice: Invoice) -> Invoice:
    """Recompute ``amount_paid`` from the payments table and sync invoice status.

    Status rules (deliberately conservative — a payment never resurrects a
    cancelled invoice and never promotes a draft):
    - fully paid  -> "paid", paid_at always following the latest payment date
    - was paid but no longer fully paid -> back to "sent"/"overdue", paid_at cleared
    - partially paid -> status untouched; the balance lives in amount_due
    """
    total_paid, latest_payment_date = (
        await session.execute(
            select(
                func.coalesce(func.sum(Payment.amount), 0),
                func.max(Payment.payment_date, type_=Date),
            ).where(Payment.invoice_id == invoice.id)
        )
    ).one()
    invoice.amount_paid = quantize_money(total_paid or 0)

    invoice_total = quantize_money(invoice.total or 0)
    fully_paid = invoice_total > 0 and invoice.amount_paid >= invoice_total

    if invoice.status not in _UNPAYABLE_STATUSES:
        if fully_paid:
            if invoice.status != "draft":
                invoice.status = "paid"
                # Restamped even when already paid: correcting a payment's date
                # has to move the income with it.
                if latest_payment_date is not None:
                    invoice.paid_at = paid_at_for(latest_payment_date)
        elif invoice.status == "paid":
            # Reverted (payment deleted or invoice total raised): fall back to
            # overdue when past due, otherwise sent.
            today = await business_today(session)
            invoice.status = "overdue" if invoice.due_date and invoice.due_date < today else "sent"
            invoice.paid_at = None

    invoice.updated_at = utc_now()
    return invoice


_AGING_BUCKETS = ("current", "1_30", "31_60", "61_90", "over_90")


def _aging_bucket(days_overdue: int) -> str:
    """Name of the aging bucket an invoice this many days past due falls in."""
    if days_overdue <= 0:
        return "current"
    if days_overdue <= 30:
        return "1_30"
    if days_overdue <= 60:
        return "31_60"
    if days_overdue <= 90:
        return "61_90"
    return "over_90"


def _add_to_aging_totals(
    by_currency: dict[str, dict], currency: str, bucket: str, outstanding: Decimal
) -> None:
    """Add one invoice's outstanding balance to its currency's bucket totals."""
    entry = by_currency.setdefault(
        currency,
        {
            "buckets": {name: Decimal("0.00") for name in _AGING_BUCKETS},
            "counts": dict.fromkeys(_AGING_BUCKETS, 0),
            "total_outstanding": Decimal("0.00"),
            "invoice_count": 0,
        },
    )
    entry["buckets"][bucket] += outstanding
    entry["counts"][bucket] += 1
    entry["total_outstanding"] += outstanding
    entry["invoice_count"] += 1


async def _find_racing_winner(
    session: AsyncSession,
    idempotency_key: str | None,
    provider: str | None,
    external_id: str | None,
) -> Payment | None:
    """The payment a concurrent call committed under the same key or provider event."""
    if idempotency_key is not None:
        existing = await PaymentService._find_by_idempotency_key(session, idempotency_key)
        if existing is not None:
            return existing
    if provider and external_id:
        existing = await PaymentService.find_by_external_id(session, provider, external_id)
        if existing is not None:
            return existing
    return None


class PaymentService:
    """Service for recording and querying invoice payments."""

    @staticmethod
    async def list_payments(session: AsyncSession, invoice_id: int) -> list[Payment]:
        """List payments for an invoice, oldest first."""
        result = await session.execute(
            select(Payment)
            .where(Payment.invoice_id == invoice_id)
            .order_by(Payment.payment_date, Payment.id)
        )
        return list(result.scalars().all())

    @staticmethod
    async def find_by_external_id(
        session: AsyncSession, provider: str, external_id: str
    ) -> Payment | None:
        """Look up a provider-created payment, for webhook idempotency."""
        result = await session.execute(
            select(Payment).where(Payment.provider == provider, Payment.external_id == external_id)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def record_payment(
        session: AsyncSession,
        invoice_id: int,
        amount: Decimal | float | int | str,
        payment_date: date | None = None,
        method: str | None = None,
        reference: str | None = None,
        notes: str | None = None,
        provider: str | None = None,
        external_id: str | None = None,
        allow_overpayment: bool = False,
        idempotency_key: str | None = None,
    ) -> Payment | None:
        """Record a payment against an invoice.

        Returns None when the invoice does not exist so callers can map that to a
        404. Raises ValueError for caller errors (bad amount, cancelled invoice,
        overpayment without an explicit opt-in).

        Pass ``idempotency_key`` to make the call replay-safe: a repeat with the
        same key returns the payment already recorded instead of adding a second
        one. This matters for partial payments specifically - the
        outstanding-balance check below already rejects a repeated *full*
        payment, but recording 40.00 twice against a 100.00 invoice would
        otherwise look like 80.00 received from one real payment. That is exactly
        what a retried tool call or a double-submitted form hits.

        Two genuinely separate payments of the same amount are still fine; they
        just need different keys.
        """
        if idempotency_key is not None:
            idempotency_key = idempotency_key.strip()
            if not idempotency_key:
                raise ValueError("idempotency_key must not be blank")

        # Locked before anything is decided: an edit raising the total at the same moment
        # would leave the invoice "paid" with a balance nobody chases, and a retry sent
        # alongside the first call would be refused instead of returning its payment.
        invoice = await session.get(Invoice, invoice_id)
        if invoice is not None:
            await lock_invoice(session, invoice)

        if idempotency_key is not None:
            existing = await PaymentService._find_by_idempotency_key(session, idempotency_key)
            if existing is not None:
                if existing.invoice_id != invoice_id:
                    raise ValueError("idempotency_key was already used for another invoice")
                return existing

        # A provider event that already landed must not be recorded twice. Before the
        # refusals below: cancelled since, the owner would be told it was not recorded.
        if provider and external_id:
            existing = await PaymentService.find_by_external_id(session, provider, external_id)
            if existing is not None:
                return existing

        if invoice is None or invoice.deleted_at is not None:
            return None

        if invoice.status in _UNPAYABLE_STATUSES:
            raise ValueError(f"Cannot record a payment against a {invoice.status} invoice")

        if getattr(invoice, "document_type", "invoice") in _UNPAYABLE_DOCUMENT_TYPES:
            raise ValueError(
                "Cannot record a payment against a quote. Convert it to an invoice first."
            )

        payment_amount = _coerce_amount(amount)

        if not allow_overpayment:
            outstanding = invoice.amount_due
            if payment_amount > outstanding:
                raise ValueError(
                    f"Payment of {payment_amount} exceeds the outstanding balance "
                    f"of {outstanding}. Pass allow_overpayment to record it anyway."
                )

        payment = Payment(
            invoice_id=invoice_id,
            amount=payment_amount,
            # Snapshot the invoice currency; payments are never cross-currency.
            currency_code=invoice.currency_code,
            payment_date=payment_date or await business_today(session),
            method=method,
            reference=reference,
            notes=notes,
            provider=provider,
            external_id=external_id,
            idempotency_key=idempotency_key,
        )
        session.add(payment)
        try:
            await session.flush()
        except IntegrityError:
            # Two concurrent calls raced past the lookup above and both tried to
            # insert the same key; the unique index let exactly one through.
            # Return the winner rather than failing the caller. The same
            # applies to (provider, external_id) from a retried Stripe webhook.
            await session.rollback()
            existing = await _find_racing_winner(session, idempotency_key, provider, external_id)
            if existing is not None:
                return existing
            raise

        if provider and invoice.status == "draft":
            # The client paid it, so they have it, although the owner put it back to
            # draft. Money on a draft counts as received in no report.
            invoice.status = "sent"
            await record_status_change(session, invoice_id, "draft", "sent")

        await recalculate_invoice_payments(session, invoice)
        # Re-check against the freshly summed payments: the pre-check above trusts the
        # amount_paid cached on the invoice.
        if not allow_overpayment and invoice.amount_paid > quantize_money(invoice.total or 0):
            await session.rollback()
            raise ValueError(
                "Payment exceeds the outstanding balance; another payment was recorded"
            )
        await record_payment_event(session, PAYMENT_RECORDED, payment)
        if provider:
            # The payment an earlier "Mark as paid" stood in for: keep one of the two.
            await lower_marked_paid_rows(session, invoice)
            await recalculate_invoice_payments(session, invoice)
        await session.commit()
        await session.refresh(payment)
        return payment

    @staticmethod
    async def _find_by_idempotency_key(
        session: AsyncSession, idempotency_key: str
    ) -> Payment | None:
        """Find a payment already recorded under this key."""
        result = await session.execute(
            select(Payment).where(Payment.idempotency_key == idempotency_key)
        )
        return result.scalar_one_or_none()

    @staticmethod
    async def update_payment(
        session: AsyncSession,
        payment_id: int,
        amount: Decimal | float | int | str | None = None,
        payment_date: date | None = None,
        method: str | None = None,
        reference: str | None = None,
        notes: str | None = None,
    ) -> Payment | None:
        """Update a recorded payment and resync the invoice."""
        payment = await session.get(Payment, payment_id)
        if payment is None:
            return None
        invoice = await session.get(Invoice, payment.invoice_id)
        if invoice is not None:
            # As in record_payment. The payment too may have changed, or gone, meanwhile.
            await lock_invoice(session, invoice)
            payment = await session.get(Payment, payment_id, populate_existing=True)
            if payment is None:
                return None

        if amount is not None:
            new_amount = _coerce_amount(amount)
            if invoice is None or invoice.deleted_at is not None:
                raise ValueError("Cannot update a payment on a missing or deleted invoice")
            if invoice.status in _UNPAYABLE_STATUSES:
                raise ValueError(f"Cannot update a payment on a {invoice.status} invoice")
            outstanding_without_this = invoice.amount_due + quantize_money(payment.amount)
            if new_amount > outstanding_without_this:
                raise ValueError(
                    f"Payment of {new_amount} exceeds the outstanding balance "
                    f"of {outstanding_without_this}"
                )
            payment.amount = new_amount
        if payment_date is not None:
            payment.payment_date = payment_date
        if method is not None:
            payment.method = method
        if reference is not None:
            payment.reference = reference
        if notes is not None:
            payment.notes = notes

        await session.flush()
        if invoice is not None:
            await recalculate_invoice_payments(session, invoice)

        await session.commit()
        await session.refresh(payment)
        return payment

    @staticmethod
    async def delete_payment(session: AsyncSession, payment_id: int) -> bool:
        """Delete a payment (hard delete) and resync the invoice."""
        payment = await session.get(Payment, payment_id)
        if payment is None:
            return False

        invoice_id = payment.invoice_id
        await record_payment_event(session, PAYMENT_DELETED, payment)
        await session.execute(delete(Payment).where(Payment.id == payment_id))
        await session.flush()

        invoice = await session.get(Invoice, invoice_id)
        if invoice is not None:
            await recalculate_invoice_payments(session, invoice)

        await session.commit()
        return True

    @staticmethod
    async def aging_report(session: AsyncSession, as_of: date | None = None) -> dict:
        """Accounts-receivable aging, bucketed by how overdue each invoice is.

        Buckets hold the *outstanding* balance (total minus payments), grouped by
        currency — amounts in different currencies are never added together.
        Drafts, quotes, cancelled and fully-paid invoices are excluded.
        """
        today = as_of or await business_today(session)

        rows = (
            await session.execute(
                select(
                    Invoice.id,
                    Invoice.invoice_number,
                    Invoice.currency_code,
                    Invoice.client_id,
                    Invoice.client_name,
                    Invoice.client_business,
                    Invoice.due_date,
                    Invoice.total,
                    Invoice.amount_paid,
                ).where(
                    Invoice.document_type == "invoice",
                    Invoice.deleted_at.is_(None),
                    Invoice.status.in_(OWED_STATUSES),
                )
            )
        ).all()

        by_currency: dict[str, dict] = {}
        invoices: list[dict] = []

        for row in rows:
            outstanding = quantize_money(row.total or 0) - quantize_money(row.amount_paid or 0)
            if outstanding <= 0:
                continue

            days_overdue = (today - row.due_date).days if row.due_date else 0
            bucket = _aging_bucket(days_overdue)

            currency = row.currency_code or "USD"
            _add_to_aging_totals(by_currency, currency, bucket, outstanding)

            invoices.append(
                {
                    "invoice_id": row.id,
                    "invoice_number": row.invoice_number,
                    "client_id": row.client_id,
                    "client_name": row.client_business or row.client_name,
                    "currency_code": currency,
                    "due_date": row.due_date.isoformat() if row.due_date else None,
                    "days_overdue": max(days_overdue, 0),
                    "bucket": bucket,
                    "total": str(quantize_money(row.total or 0)),
                    "amount_paid": str(quantize_money(row.amount_paid or 0)),
                    "amount_due": str(outstanding),
                }
            )

        invoices.sort(key=lambda item: (-item["days_overdue"], item["invoice_number"]))

        return {
            "as_of": today.isoformat(),
            "buckets": _AGING_BUCKETS,
            "by_currency": {
                currency: {
                    "buckets": {name: str(value) for name, value in data["buckets"].items()},
                    "counts": data["counts"],
                    "total_outstanding": str(data["total_outstanding"]),
                    "invoice_count": data["invoice_count"],
                }
                for currency, data in by_currency.items()
            },
            "invoices": invoices,
        }
