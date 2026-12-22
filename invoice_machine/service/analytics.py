"""Analytics service: currency-aware aggregation shared by REST and MCP.

Money is never summed across currencies. Aggregates are grouped by
``currency_code``; results expose a single "primary" currency at the top level
plus a ``by_currency`` breakdown so multi-currency data is never collapsed or
mislabeled. Both the REST endpoints and the MCP tools call these functions so
the two surfaces cannot drift.
"""

from __future__ import annotations

from collections.abc import Sequence
from datetime import date, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import ColumnElement, Integer, Row, and_, case, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import BusinessProfile, Invoice, Payment
from invoice_machine.service.clients import ClientService
from invoice_machine.service.common import (
    BILLED_STATUSES,
    OWED_STATUSES,
    amount_due_expr,
    convert_to_base,
    format_currency,
    past_due_expr,
    quantize_money,
)
from invoice_machine.service.reminders import business_today


async def default_currency(session: AsyncSession) -> str:
    """Return the business default currency (fallback USD)."""
    profile = await BusinessProfile.get(session)
    return (profile.default_currency_code if profile else None) or "USD"


def pick_primary_currency(per_currency: dict[str, dict], default_cur: str) -> str:
    """Choose the headline currency: the default if it has activity, else the
    most active currency present, else the default."""
    if default_cur in per_currency:
        return default_cur
    if per_currency:
        return max(per_currency, key=lambda c: per_currency[c].get("invoice_count", 0))
    return default_cur


def _month_bounds(today: date) -> tuple[date, date]:
    """First and last day of the month ``today`` falls in."""
    first = today.replace(day=1)
    return first, (first + timedelta(days=32)).replace(day=1) - timedelta(days=1)


def _billed_paid_expr():
    """Money received on billed invoices, partial payments included."""
    return func.coalesce(
        func.sum(
            case(
                (Invoice.status.in_(BILLED_STATUSES), func.coalesce(Invoice.amount_paid, 0)),
                else_=0,
            )
        ),
        0,
    )


def _received_filter(from_date: date, to_date: date) -> ColumnElement[bool]:
    """Payments in the range on the same invoices whose amount_paid counts as "paid"."""
    return and_(
        Payment.payment_date >= from_date,
        Payment.payment_date <= to_date,
        Invoice.document_type == "invoice",
        Invoice.deleted_at.is_(None),
        Invoice.status.in_(BILLED_STATUSES),
    )


async def _received_by_currency(
    session: AsyncSession, from_date: date, to_date: date
) -> dict[str, Decimal]:
    """Payments dated in the range, per currency.

    Kept apart from the invoice queries: joining payments into those would count an
    invoice once per payment.
    """
    rows = await session.execute(
        select(Payment.currency_code, func.sum(Payment.amount))
        .join(Invoice, Payment.invoice_id == Invoice.id)
        .where(_received_filter(from_date, to_date))
        .group_by(Payment.currency_code)
    )
    return {currency: quantize_money(amount) for currency, amount in rows}


def _is_overdue_expr(today: date) -> ColumnElement[bool]:
    """SQL twin of common.is_overdue."""
    return or_(Invoice.status == "overdue", past_due_expr(today))


def _dashboard_money_query(base_filter: ColumnElement[bool], today: date):
    """Outstanding balance and the overdue part of it, one row per currency."""
    return (
        select(
            Invoice.currency_code.label("currency"),
            func.coalesce(
                func.sum(
                    case(
                        (Invoice.status.in_(OWED_STATUSES), amount_due_expr()),
                        else_=0,
                    )
                ),
                0,
            ).label("outstanding"),
            func.coalesce(
                func.sum(case((_is_overdue_expr(today), amount_due_expr()), else_=0)), 0
            ).label("overdue"),
            func.count(Invoice.id).label("invoice_count"),
        )
        .where(base_filter)
        .group_by(Invoice.currency_code)
    )


async def dashboard_summary(session: AsyncSession) -> dict:
    """Dashboard totals (outstanding, overdue, paid-this-month) grouped by currency.

    Paid this month is the payments dated in the business's current month, so a
    part payment counts when it arrives rather than when the invoice is settled.
    """
    today = await business_today(session)
    received = await _received_by_currency(session, *_month_bounds(today))

    base_filter = and_(
        Invoice.document_type == "invoice",
        Invoice.deleted_at.is_(None),
    )

    money_rows = (await session.execute(_dashboard_money_query(base_filter, today))).all()

    counts = (
        await session.execute(
            select(
                func.count(case((Invoice.status == "draft", 1))).label("draft_count"),
                func.count(Invoice.id).label("invoice_count"),
            ).where(base_filter)
        )
    ).one()

    default_cur = await default_currency(session)
    per_currency = {
        (row.currency or default_cur): {
            "outstanding": quantize_money(row.outstanding),
            "overdue": quantize_money(row.overdue),
            "paid_this_month": received.get(row.currency or default_cur, Decimal("0.00")),
            "invoice_count": row.invoice_count or 0,
        }
        for row in money_rows
    }
    # A payment keeps the currency it was recorded in, whatever its invoice says now.
    for currency, amount in received.items():
        per_currency.setdefault(
            currency,
            {
                "outstanding": Decimal("0.00"),
                "overdue": Decimal("0.00"),
                "paid_this_month": amount,
                "invoice_count": 0,
            },
        )
    primary = pick_primary_currency(per_currency, default_cur)
    zero = Decimal("0.00")
    prim = per_currency.get(
        primary, {"outstanding": zero, "overdue": zero, "paid_this_month": zero}
    )

    return {
        "currency": primary,
        "total_outstanding": str(prim["outstanding"]),
        "total_outstanding_formatted": format_currency(prim["outstanding"], primary),
        "total_overdue": str(prim["overdue"]),
        "total_overdue_formatted": format_currency(prim["overdue"], primary),
        "paid_this_month": str(prim["paid_this_month"]),
        "paid_this_month_formatted": format_currency(prim["paid_this_month"], primary),
        "draft_count": counts.draft_count or 0,
        "invoice_count": counts.invoice_count or 0,
        "by_currency": {
            cur: {
                "outstanding": str(vals["outstanding"]),
                "outstanding_formatted": format_currency(vals["outstanding"], cur),
                "overdue": str(vals["overdue"]),
                "overdue_formatted": format_currency(vals["overdue"], cur),
                "paid_this_month": str(vals["paid_this_month"]),
                "paid_this_month_formatted": format_currency(vals["paid_this_month"], cur),
            }
            for cur, vals in per_currency.items()
        },
        "other_currencies": [c for c in per_currency if c != primary],
    }


def _bucket_totals(vals: dict, cur: str) -> dict:
    invoiced = vals.get("invoiced", Decimal("0.00"))
    paid = vals.get("paid", Decimal("0.00"))
    received = vals.get("received", Decimal("0.00"))
    draft = vals.get("draft", Decimal("0.00"))
    outstanding = vals.get("outstanding", Decimal("0.00"))
    overdue = vals.get("overdue", Decimal("0.00"))
    return {
        "invoiced": str(invoiced),
        "invoiced_formatted": format_currency(invoiced, cur),
        "paid": str(paid),
        "paid_formatted": format_currency(paid, cur),
        "received": str(received),
        "received_formatted": format_currency(received, cur),
        "outstanding": str(outstanding),
        "outstanding_formatted": format_currency(outstanding, cur),
        "draft": str(draft),
        "draft_formatted": format_currency(draft, cur),
        "overdue": str(overdue),
        "overdue_formatted": format_currency(overdue, cur),
        "invoice_count": vals.get("invoice_count", 0),
    }


async def _period_currency_rows(session: AsyncSession, period_filter) -> Sequence[Row[Any]]:
    return (
        await session.execute(
            select(
                Invoice.currency_code.label("currency"),
                func.count(Invoice.id).label("invoice_count"),
                func.coalesce(
                    func.sum(case((Invoice.status.in_(BILLED_STATUSES), Invoice.total), else_=0)),
                    0,
                ).label("total_invoiced"),
                _billed_paid_expr().label("total_paid"),
                func.coalesce(
                    func.sum(case((Invoice.status == "draft", Invoice.total), else_=0)), 0
                ).label("total_draft"),
            )
            .where(period_filter)
            .group_by(Invoice.currency_code)
        )
    ).all()


async def _outstanding_currency_rows(
    session: AsyncSession, global_filter, today: date
) -> Sequence[Row[Any]]:
    return (
        await session.execute(
            select(
                Invoice.currency_code.label("currency"),
                func.coalesce(
                    func.sum(
                        case(
                            (Invoice.status.in_(OWED_STATUSES), amount_due_expr()),
                            else_=0,
                        )
                    ),
                    0,
                ).label("total_outstanding"),
                func.coalesce(
                    func.sum(case((_is_overdue_expr(today), amount_due_expr()), else_=0)),
                    0,
                ).label("total_overdue"),
            )
            .where(global_filter)
            .group_by(Invoice.currency_code)
        )
    ).all()


def _merge_currency_buckets(
    period_rows, outstanding_rows, received: dict[str, Decimal], default_cur: str
) -> dict[str, dict]:
    """Merge the row sets keyed by currency.

    Insertion order is period rows first: ``by_currency`` and
    ``other_currencies`` are serialized in this order.
    """
    per_currency: dict[str, dict] = {}
    for row in period_rows:
        bucket = per_currency.setdefault(row.currency or default_cur, {})
        bucket["invoice_count"] = row.invoice_count or 0
        bucket["invoiced"] = quantize_money(row.total_invoiced)
        bucket["paid"] = quantize_money(row.total_paid)
        bucket["draft"] = quantize_money(row.total_draft)
    for row in outstanding_rows:
        bucket = per_currency.setdefault(row.currency or default_cur, {})
        bucket["outstanding"] = quantize_money(row.total_outstanding)
        bucket["overdue"] = quantize_money(row.total_overdue)
    for currency, amount in received.items():
        per_currency.setdefault(currency, {})["received"] = amount
    return per_currency


def _period_expression(group_by: str, column):
    if group_by == "month":
        return func.strftime("%Y-%m", column)
    if group_by == "quarter":
        return func.printf(
            "%d-Q%d",
            func.cast(func.strftime("%Y", column), Integer),
            (func.cast(func.strftime("%m", column), Integer) - 1) / 3 + 1,
        )
    return func.strftime("%Y", column)


async def _period_breakdown(
    session: AsyncSession,
    period_filter,
    received_filter: ColumnElement[bool],
    group_by: str,
    primary: str,
) -> list[dict]:
    """Per-period totals in the primary currency.

    Invoiced and paid belong to the period the invoice was issued in; received
    belongs to the period the payment is dated in, which may have no invoices.
    """
    period_expr = _period_expression(group_by, Invoice.issue_date)
    rows = (
        await session.execute(
            select(
                period_expr.label("period"),
                func.count(Invoice.id).label("count"),
                func.coalesce(
                    func.sum(case((Invoice.status.in_(BILLED_STATUSES), Invoice.total), else_=0)),
                    0,
                ).label("invoiced"),
                _billed_paid_expr().label("paid"),
            )
            .where(and_(period_filter, Invoice.currency_code == primary))
            .group_by(period_expr)
        )
    ).all()
    received_period = _period_expression(group_by, Payment.payment_date)
    received_rows = await session.execute(
        select(received_period, func.sum(Payment.amount))
        .join(Invoice, Payment.invoice_id == Invoice.id)
        .where(received_filter, Payment.currency_code == primary)
        .group_by(received_period)
    )

    issued = {row.period: row for row in rows}
    received = {period: amount for period, amount in received_rows}
    breakdown = []
    for period in sorted(issued.keys() | received.keys()):
        row = issued.get(period)
        amounts = {
            "invoiced": quantize_money(row.invoiced if row else 0),
            "paid": quantize_money(row.paid if row else 0),
            "received": quantize_money(received.get(period, 0)),
        }
        entry: dict[str, Any] = {"period": period, "count": row.count if row else 0}
        for name, amount in amounts.items():
            entry[name] = str(amount)
            entry[f"{name}_formatted"] = format_currency(amount, primary)
        breakdown.append(entry)
    return breakdown


async def revenue_summary(
    session: AsyncSession,
    from_date_parsed: date | None = None,
    to_date_parsed: date | None = None,
    group_by: str = "month",
) -> dict:
    """Revenue summary grouped by currency, with period breakdown.

    The range defaults to this year so far, in the business timezone.

    Period-scoped metrics (invoiced/paid/draft) honor the date range; point-in-
    time metrics (outstanding/overdue) reflect current state across all invoices.
    Overdue = status "overdue" OR (status "sent" AND past due).

    Two views of money in: ``paid`` is everything paid so far on invoices *issued*
    in the range, ``received`` is payments *dated* in the range.
    """
    today = await business_today(session)
    from_date_parsed = from_date_parsed or date(today.year, 1, 1)
    to_date_parsed = to_date_parsed or today
    period_filter = and_(
        Invoice.document_type == "invoice",
        Invoice.issue_date >= from_date_parsed,
        Invoice.issue_date <= to_date_parsed,
        Invoice.deleted_at.is_(None),
    )
    global_filter = and_(
        Invoice.document_type == "invoice",
        Invoice.deleted_at.is_(None),
    )

    period_rows = await _period_currency_rows(session, period_filter)
    outstanding_rows = await _outstanding_currency_rows(session, global_filter, today)
    received = await _received_by_currency(session, from_date_parsed, to_date_parsed)
    default_cur = await default_currency(session)

    per_currency = _merge_currency_buckets(period_rows, outstanding_rows, received, default_cur)
    primary = pick_primary_currency(per_currency, default_cur)
    breakdown = await _period_breakdown(
        session,
        period_filter,
        _received_filter(from_date_parsed, to_date_parsed),
        group_by,
        primary,
    )

    return {
        "period": f"{from_date_parsed} to {to_date_parsed}",
        "currency": primary,
        "totals": _bucket_totals(per_currency.get(primary, {}), primary),
        "by_currency": {cur: _bucket_totals(vals, cur) for cur, vals in per_currency.items()},
        "other_currencies": [c for c in per_currency if c != primary],
        "breakdown": breakdown,
    }


def _rate_into(base_currency: str, row: Row[Any]) -> Decimal | None:
    """The invoice's rate into ``base_currency``, or None if it has none.

    A rate recorded against another default currency says nothing about this one. A
    rate with no recorded base is trusted: only one entered by hand on an invoice
    older than exchange rates looks like that.
    """
    base = base_currency.upper()
    if (row.currency_code or base).upper() == base:
        return Decimal("1")
    if (row.base_currency_code or base).upper() != base:
        return None
    return row.exchange_rate


async def consolidated_summary(
    session: AsyncSession,
    from_date_parsed: date | None = None,
    to_date_parsed: date | None = None,
) -> dict:
    """Single-currency roll-up of invoiced/paid/outstanding, with coverage stats.

    Multi-currency totals are otherwise never combined (see the module docstring).
    This opt-in view converts each invoice using the exchange rate captured on it
    at issue time, and is explicit about what it could not convert: invoices with
    no recorded rate, or a rate into a previous default currency, are excluded and
    counted in ``uncovered``, so a partial picture can never be mistaken for a
    complete one.
    """
    profile = await BusinessProfile.get(session)
    base_currency = (profile.default_currency_code if profile else None) or "USD"

    conditions = [
        Invoice.document_type == "invoice",
        Invoice.deleted_at.is_(None),
    ]
    if from_date_parsed:
        conditions.append(Invoice.issue_date >= from_date_parsed)
    if to_date_parsed:
        conditions.append(Invoice.issue_date <= to_date_parsed)

    rows = (
        await session.execute(
            select(
                Invoice.currency_code,
                Invoice.status,
                Invoice.total,
                Invoice.amount_paid,
                Invoice.exchange_rate,
                Invoice.base_currency_code,
            ).where(*conditions)
        )
    ).all()

    invoiced = Decimal("0.00")
    paid = Decimal("0.00")
    outstanding = Decimal("0.00")
    covered_count = 0
    uncovered_count = 0
    uncovered_currencies: dict[str, int] = {}

    for row in rows:
        rate = _rate_into(base_currency, row)
        if rate is None:
            uncovered_count += 1
            currency = row.currency_code or base_currency
            uncovered_currencies[currency] = uncovered_currencies.get(currency, 0) + 1
            continue

        covered_count += 1
        total_base = convert_to_base(row.total or 0, rate) or Decimal("0.00")
        paid_base = convert_to_base(row.amount_paid or 0, rate) or Decimal("0.00")

        # Money taken against a draft or cancelled invoice is not billed revenue.
        if row.status in BILLED_STATUSES:
            invoiced += total_base
            paid += paid_base
        if row.status in ("sent", "overdue"):
            outstanding += max(total_base - paid_base, Decimal("0.00"))

    total_count = covered_count + uncovered_count
    return {
        "currency": base_currency,
        "invoiced": str(quantize_money(invoiced)),
        "invoiced_formatted": format_currency(invoiced, base_currency),
        "paid": str(quantize_money(paid)),
        "paid_formatted": format_currency(paid, base_currency),
        "outstanding": str(quantize_money(outstanding)),
        "outstanding_formatted": format_currency(outstanding, base_currency),
        "coverage": {
            "converted_invoices": covered_count,
            "total_invoices": total_count,
            # Invoices with no usable rate are NOT in the totals above.
            "uncovered_invoices": uncovered_count,
            "uncovered_by_currency": uncovered_currencies,
            "complete": uncovered_count == 0,
        },
    }


async def client_lifetime_values(
    session: AsyncSession,
    client_id: int | None = None,
    limit: int = 20,
) -> list[dict]:
    """Per-client lifetime value in the client's dominant currency."""
    stats = await ClientService.get_client_invoice_stats(session, client_id=client_id, limit=limit)
    return [
        {
            "client_id": stat["client_id"],
            "name": stat["name"],
            "email": stat["email"],
            "currency": stat["currency"],
            "total_invoiced": str(stat["total_invoiced"]),
            "total_invoiced_formatted": format_currency(stat["total_invoiced"], stat["currency"]),
            "total_paid": str(stat["total_paid"]),
            "total_paid_formatted": format_currency(stat["total_paid"], stat["currency"]),
            "total_outstanding": str(stat["total_outstanding"]),
            "total_outstanding_formatted": format_currency(
                stat["total_outstanding"], stat["currency"]
            ),
            "invoice_count": stat["invoice_count"],
            "paid_invoice_count": stat["paid_invoice_count"],
            "by_currency": stat["by_currency"],
            "first_invoice": stat["first_invoice"].isoformat() if stat["first_invoice"] else None,
            "last_invoice": stat["last_invoice"].isoformat() if stat["last_invoice"] else None,
        }
        for stat in stats
    ]
