"""Shared service-layer helpers."""

import re
from collections.abc import Awaitable, Callable
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from typing import TypeVar

from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from invoice_machine.database import (
    BusinessProfile,
    Client,
    Invoice,
    InvoiceEvent,
    InvoiceItem,
    RecurringSchedule,
)

_Row = TypeVar("_Row")

# Matches auto-generated numbers like "20260115-1" or "Q-20260115-3".
_AUTO_INVOICE_NUMBER_RE = re.compile(r"^(Q-)?\d{8}-\d+$")


def is_auto_invoice_number(number: str | None) -> bool:
    """Return True if a number looks auto-generated (vs. a manual override)."""
    return bool(number) and _AUTO_INVOICE_NUMBER_RE.fullmatch(number) is not None


# All monetary values are rounded to 2 decimal places. SQLite does not enforce
# DECIMAL(10,2) scale, so quantization must happen in Python before persisting.
CENTS = Decimal("0.01")

# Statuses that count as actually billed. Excludes "draft" (not yet issued) and
# "cancelled" (voided) so neither inflates invoiced/revenue/LTV totals.
BILLED_STATUSES = ("sent", "paid", "overdue")

# Billed statuses that can still carry a balance the client owes.
OWED_STATUSES = ("sent", "overdue")


def amount_due_expr() -> ColumnElement[Decimal]:
    """SQL twin of Invoice.amount_due: the balance, not the paper total, never negative."""
    return func.max(Invoice.total - func.coalesce(Invoice.amount_paid, 0), 0)


def past_due_expr(today: date) -> ColumnElement[bool]:
    """Sent invoices the overdue sweep will mark on its next run.

    The is_not(None) keeps this 0 rather than NULL without a due date, so it can be
    negated.
    """
    return and_(
        Invoice.status == "sent",
        Invoice.document_type == "invoice",
        Invoice.due_date.is_not(None),
        Invoice.due_date < today,
        func.coalesce(Invoice.amount_paid, 0) < Invoice.total,
    )


def is_overdue(invoice: Invoice, today: date) -> bool:
    """Whether to present an invoice as overdue: marked so, or past_due_expr holds."""
    if invoice.status == "overdue":
        return True
    return (
        invoice.status == "sent"
        and invoice.document_type == "invoice"
        and invoice.due_date is not None
        and invoice.due_date < today
        and invoice.amount_due > 0
    )


def takes_online_payment(profile: BusinessProfile, invoice: Invoice) -> bool:
    """Whether the client can pay this by card: payments on, an invoice, something owed.

    The page, the PDF and the email all ask here, so none of them offers a payment the
    others refuse. A quote is not a bill, and money paid on a cancelled or settled
    invoice would have to be refunded.
    """
    return bool(
        profile.payments_enabled
        and invoice.document_type != "quote"
        and invoice.status != "cancelled"
        and invoice.amount_due > 0
    )


def quantize_money(amount: Decimal | float | int | str) -> Decimal:
    """Round a monetary amount to 2 decimal places (ROUND_HALF_UP)."""
    return Decimal(str(amount)).quantize(CENTS, rounding=ROUND_HALF_UP)


# Currencies with no minor unit: 1 yen is the smallest amount that exists.
_ZERO_DECIMAL_CURRENCIES = frozenset(
    "BIF CLP DJF GNF JPY KMF KRW MGA PYG RWF UGX VND VUV XAF XOF XPF".split()
)
# Currencies with 1000 minor units to the major unit.
_THREE_DECIMAL_CURRENCIES = frozenset({"BHD", "JOD", "KWD", "OMR", "TND"})


def currency_exponent(currency_code: str | None) -> int:
    """Number of decimal places in the currency's minor unit."""
    code = (currency_code or "USD").upper()
    if code in _ZERO_DECIMAL_CURRENCIES:
        return 0
    if code in _THREE_DECIMAL_CURRENCIES:
        return 3
    return 2


def round_for_currency(amount: Decimal | float | int | str, currency_code: str | None) -> Decimal:
    """Round to what the currency can express, stored at two places.

    Tax on a yen invoice otherwise produces an amount nobody can pay. Capped at two
    places even for three-decimal currencies: that is the scale money is stored at.
    """
    step = Decimal(1).scaleb(-min(currency_exponent(currency_code), 2))
    return quantize_money(Decimal(str(amount)).quantize(step, rounding=ROUND_HALF_UP))


def line_item_total(
    unit_price: Decimal | float | int | str,
    quantity: Decimal | float | int | str,
    currency_code: str | None = None,
) -> Decimal:
    """Compute a line-item total, rounded to what the currency can express."""
    return round_for_currency(Decimal(str(unit_price)) * Decimal(str(quantity)), currency_code)


# Quantities support up to 3 decimal places (e.g. 1.5 hours, 0.25 hours).
QUANTITY_PRECISION = Decimal("0.001")


def quantize_quantity(value: Decimal | float | int | str) -> Decimal:
    """Coerce a line-item quantity to a positive Decimal (max 3dp)."""
    try:
        qty = Decimal(str(value)).quantize(QUANTITY_PRECISION, rounding=ROUND_HALF_UP)
    except (ArithmeticError, ValueError, TypeError):
        raise ValueError("Quantity must be a number") from None
    if qty <= 0:
        raise ValueError("Quantity must be greater than 0")
    return qty


def format_quantity(value: Decimal | float | int | str) -> str:
    """Render a quantity without trailing zeros ("2", "1.5", "0.25")."""
    text = f"{Decimal(str(value)):.3f}".rstrip("0").rstrip(".")
    return text or "0"


VALID_UNIT_TYPES = {"qty", "hours"}


def normalize_line_items(
    items: list[dict] | None,
    currency_code: str | None = None,
    *,
    round_prices: bool = False,
) -> list[dict]:
    """Validate and normalize raw line-item dicts.

    Coerces quantity/unit_price (tolerant of str/float from MCP or stored JSON),
    rejects negative prices and unknown unit types, and computes the rounded
    line total. Used by both invoice creation and recurring-schedule saves so a
    bad item fails fast at the API boundary instead of poisoning later generation.

    ``round_prices`` is for items saved before sub-cent prices were refused.
    """
    normalized: list[dict] = []
    for index, item_data in enumerate(items or []):
        quantity = quantize_quantity(item_data.get("quantity", 1))
        unit_price = normalize_unit_price(item_data.get("unit_price", 0), round_finer=round_prices)
        unit_type = item_data.get("unit_type", "qty")
        if unit_type not in VALID_UNIT_TYPES:
            raise ValueError(f"Invalid unit type. Must be one of: {sorted(VALID_UNIT_TYPES)}")
        normalized.append(
            {
                "description": item_data.get("description", ""),
                "quantity": quantity,
                "unit_type": unit_type,
                "unit_price": unit_price,
                "total": line_item_total(unit_price, quantity, currency_code),
                "sort_order": item_data.get("sort_order", index),
            }
        )
    return normalized


async def generate_invoice_number(
    session: AsyncSession, issue_date: date, document_type: str = "invoice"
) -> str:
    """Generate an invoice or quote number for a specific issue date."""
    date_prefix = issue_date.strftime("%Y%m%d")
    prefix = "Q-" if document_type == "quote" else ""
    search_prefix = f"{prefix}{date_prefix}"

    result = await session.execute(
        select(Invoice.invoice_number).where(Invoice.invoice_number.like(f"{search_prefix}-%"))
    )
    existing_numbers = result.scalars().all()

    max_seq = 0
    for num in existing_numbers:
        try:
            parts = num[2:].split("-") if num.startswith("Q-") else num.split("-")
            if len(parts) == 2 and parts[0] == date_prefix:
                max_seq = max(max_seq, int(parts[1]))
        except (ValueError, IndexError):
            continue

    return f"{prefix}{date_prefix}-{max_seq + 1}"


VALID_DOCUMENT_TYPES = ("invoice", "quote")


def validate_document_fields(
    payment_terms_days: int | None = None,
    tax_rate: Decimal | None = None,
    document_type: str | None = None,
) -> None:
    """Range-check fields MCP passes straight through (REST also checks them in its schemas)."""
    if payment_terms_days is not None and not (0 <= payment_terms_days <= 365):
        raise ValueError("Payment terms must be between 0 and 365 days")
    normalize_tax_rate(tax_rate)
    if document_type is not None and document_type not in VALID_DOCUMENT_TYPES:
        raise ValueError(f"Invalid document type. Must be one of: {list(VALID_DOCUMENT_TYPES)}")


def normalize_tax_rate(value: Decimal | float | int | str | None) -> Decimal | None:
    """Validate a tax percentage: 0 to 100 with at most three decimals.

    Finer rates are refused rather than rounded. The first calculation would use the
    exact rate and every later one the stored rate, so editing a typo would change
    what the client owes.
    """
    if value is None:
        return None
    try:
        rate = Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        raise ValueError("Tax rate must be a number") from None
    if not rate.is_finite() or not 0 <= rate <= 100:
        raise ValueError("Tax rate must be between 0 and 100")
    if rate != rate.quantize(Decimal("0.001")):
        raise ValueError("Tax rate supports at most 3 decimal places")
    two_places = rate.quantize(Decimal("0.01"))
    return two_places if two_places == rate else rate.quantize(Decimal("0.001"))


# Room for rupiah and dong prices, which run to hundreds of millions.
MAX_UNIT_PRICE = Decimal("1000000000000")


def normalize_unit_price(
    value: Decimal | float | int | str, *, round_finer: bool = False
) -> Decimal:
    """Validate a unit price: finite, not negative, at most two decimals.

    A finer price is refused rather than rounded: 10,000 words at $0.085 would be
    billed as $900 instead of $850.
    """
    try:
        price = Decimal(str(value))
    except (ArithmeticError, ValueError, TypeError):
        raise ValueError("Unit price must be a number") from None
    if not price.is_finite():
        raise ValueError("Unit price must be a finite number")
    if price < 0:
        raise ValueError("Unit price cannot be negative")
    if price > MAX_UNIT_PRICE:
        raise ValueError("Unit price is too large")
    if price != quantize_money(price) and not round_finer:
        raise ValueError(
            "Unit price supports at most 2 decimal places. For a finer rate, enter the "
            "line's full amount with a quantity of 1."
        )
    return quantize_money(price)


def normalize_currency_code(value: str | None) -> str | None:
    """Upper-case a three-letter currency code; empty means "not given"."""
    code = (value or "").strip().upper()
    if not code:
        return None
    if not (len(code) == 3 and code.isascii() and code.isalpha()):
        raise ValueError("Currency must be a 3-letter code such as USD")
    return code


def resolve_currency(
    currency_code: str | None,
    client: Client | None = None,
    business: BusinessProfile | None = None,
) -> str:
    """Pick the explicit currency, then the client's, then the business default."""
    return (
        normalize_currency_code(currency_code)
        or normalize_currency_code(client.preferred_currency if client else None)
        or normalize_currency_code(business.default_currency_code if business else None)
        or "USD"
    )


def resolve_payment_terms(
    payment_terms_days: int | None,
    client: Client | None = None,
    business: BusinessProfile | None = None,
) -> int:
    """Pick invoice, client, then business terms; 0 is "due on receipt", not unset."""
    for terms in (
        payment_terms_days,
        client.payment_terms_days if client else None,
        business.default_payment_terms_days if business else None,
    ):
        if terms is not None:
            return terms
    return 30


def calculate_due_date(
    issue_date: date,
    payment_terms_days: int | None = None,
    explicit_due_date: date | None = None,
    client: Client | None = None,
    business: BusinessProfile | None = None,
) -> date:
    """Calculate invoice due date using invoice, client, business, then default terms."""
    if explicit_due_date:
        return explicit_due_date

    terms = resolve_payment_terms(payment_terms_days, client, business)
    try:
        return issue_date + timedelta(days=terms)
    except OverflowError:
        raise ValueError("The due date is too far in the future") from None


async def recalculate_invoice_totals(session: AsyncSession, invoice: Invoice):
    """Recalculate subtotal, tax, and total from current line items."""
    result = await session.execute(
        select(InvoiceItem.total).where(InvoiceItem.invoice_id == invoice.id)
    )
    item_totals = result.scalars().all()

    currency = invoice.currency_code
    subtotal = round_for_currency(
        sum((Decimal(str(total)) for total in item_totals), Decimal("0")), currency
    )
    invoice.subtotal = subtotal

    if invoice.tax_enabled and invoice.tax_rate and invoice.tax_rate > 0:
        invoice.tax_amount = round_for_currency(
            subtotal * invoice.tax_rate / Decimal("100"), currency
        )
    else:
        invoice.tax_amount = Decimal("0.00")

    invoice.total = quantize_money(subtotal + invoice.tax_amount)


def snapshot_client_info(client: Client, invoice: Invoice) -> None:
    """Copy client details onto an invoice so the document remains historically stable."""
    invoice.client_name = client.name
    invoice.client_business = client.business_name
    invoice.client_email = client.email

    address_lines: list[str] = []
    street_parts = [part for part in [client.address_line1, client.address_line2] if part]
    if street_parts:
        address_lines.append(", ".join(street_parts))

    city_line_parts = []
    if client.city:
        city_line_parts.append(client.city)
    if client.state:
        city_line_parts.append(client.state)
    if city_line_parts:
        city_line = ", ".join(city_line_parts)
        if client.postal_code:
            city_line += f" {client.postal_code}"
        address_lines.append(city_line)
    elif client.postal_code:
        address_lines.append(client.postal_code)

    if client.country:
        address_lines.append(client.country)

    invoice.client_address = "\n".join(address_lines) if address_lines else None


def resolve_exchange_rate(
    business: BusinessProfile | None,
    currency_code: str,
    explicit_rate: Decimal | None = None,
) -> Decimal | None:
    """Resolve the rate converting ``currency_code`` into the business base currency.

    Precedence: an explicit per-invoice rate, then the profile's configured rate
    table, then 1 when the invoice already *is* in the base currency. Returns None
    when no rate is known — consolidated reporting then excludes the invoice and
    reports it as uncovered instead of inventing a rate.
    """
    if explicit_rate is not None:
        rate = Decimal(str(explicit_rate))
        if not rate.is_finite() or rate <= 0:
            raise ValueError("Exchange rate must be a positive number")
        return rate

    base = (business.default_currency_code if business else None) or "USD"
    code = (currency_code or base).upper()
    if code == base.upper():
        return Decimal("1")

    if business is not None:
        configured = business.fx_rates_map.get(code)
        if configured is not None:
            return configured

    return None


def convert_to_base(
    amount: Decimal | float | int | str, exchange_rate: Decimal | None
) -> Decimal | None:
    """Convert an amount into the base currency, or None when no rate is known."""
    if exchange_rate is None:
        return None
    return quantize_money(Decimal(str(amount)) * Decimal(str(exchange_rate)))


def format_currency(amount: Decimal | float | str, currency_code: str = "USD") -> str:
    """Format a money value for display: two decimals, or none for yen and the like.

    A fraction of a yen is still printed. A price of 0.50 a word is valid, and showing
    it as 1 would contradict the line total beside it.
    """
    amount = quantize_money(amount)
    whole = currency_exponent(currency_code) == 0 and amount == amount.to_integral_value()
    text = f"{amount:,.{0 if whole else 2}f}"
    return f"${text}" if currency_code == "USD" else f"{text} {currency_code}"


def delete_invoice_pdf_files(pdf_paths: list[str]) -> int:
    """Best-effort removal of generated PDFs for permanently deleted invoices."""
    import logging
    import os

    from invoice_machine.config import get_settings
    from invoice_machine.utils import confined_file

    logger = logging.getLogger(__name__)
    pdf_dir = get_settings().pdf_dir

    removed = 0
    for stored_path in pdf_paths:
        if not stored_path:
            continue
        # Stored as "pdfs/<name>.pdf"; only ever touch that one directory.
        name = os.path.basename(stored_path)
        candidate = confined_file(pdf_dir, name)
        if candidate is None:
            continue
        try:
            if candidate.is_file():
                candidate.unlink()
                removed += 1
        except OSError as exc:
            logger.warning("Could not delete PDF %s: %s", name, exc)
    return removed


async def list_trashed(session: AsyncSession) -> list[dict]:
    """Trashed clients and invoices, newest first, with days left before auto-purge."""
    from invoice_machine.config import get_settings
    from invoice_machine.utils import ensure_utc, utc_now

    retention_days = get_settings().trash_retention_days
    now = utc_now()
    # Column-only selects: whole Invoice entities would pull in each one's
    # selectin-loaded line items just to render a name and a date.
    clients = await session.execute(
        select(Client.id, Client.name, Client.business_name, Client.deleted_at).where(
            Client.deleted_at.is_not(None)
        )
    )
    invoices = await session.execute(
        select(Invoice.id, Invoice.invoice_number, Invoice.deleted_at).where(
            Invoice.deleted_at.is_not(None)
        )
    )
    rows = [
        ("client", row.id, row.business_name or row.name or "Unknown Client", row.deleted_at)
        for row in clients
    ] + [("invoice", row.id, row.invoice_number, row.deleted_at) for row in invoices]

    items = []
    for kind, row_id, name, deleted in rows:
        deleted_at = ensure_utc(deleted)
        if deleted_at is None:
            continue
        items.append(
            {
                "type": kind,
                "id": row_id,
                "name": name,
                "deleted_at": deleted_at,
                "days_until_purge": retention_days
                - int((now - deleted_at).total_seconds() / 86400),
            }
        )
    items.sort(key=lambda item: item["deleted_at"], reverse=True)
    return items


async def purge_trashed_records(
    session: AsyncSession,
    deleted_before: datetime | None = None,
) -> dict[str, int]:
    """Delete trashed invoices and only then delete unreferenced trashed clients.

    Also removes the generated PDF for each purged invoice.
    """
    invoice_conditions: list[ColumnElement[bool]] = [Invoice.deleted_at.is_not(None)]
    client_conditions: list[ColumnElement[bool]] = [Client.deleted_at.is_not(None)]
    if deleted_before is not None:
        invoice_conditions.append(Invoice.deleted_at < deleted_before)
        client_conditions.append(Client.deleted_at < deleted_before)

    invoice_filter = and_(*invoice_conditions)
    client_filter = and_(*client_conditions)
    remaining_invoice_exists = select(Invoice.id).where(Invoice.client_id == Client.id).exists()

    # Capture the PDF paths before the rows go away.
    doomed_pdfs = [
        path
        for path in (
            await session.execute(select(Invoice.pdf_path).where(invoice_filter))
        ).scalars()
        if path
    ]

    invoice_count = int(
        (await session.execute(select(func.count(Invoice.id)).where(invoice_filter))).scalar() or 0
    )
    invoice_ids = select(Invoice.id).where(invoice_filter)
    await session.execute(
        update(RecurringSchedule)
        .where(RecurringSchedule.last_invoice_id.in_(invoice_ids))
        .values(last_invoice_id=None)
    )
    # The conversion links are not foreign keys, and SQLite can reuse a purged id.
    await session.execute(
        update(Invoice)
        .where(Invoice.converted_to_invoice_id.in_(invoice_ids))
        .values(converted_to_invoice_id=None)
    )
    await session.execute(
        update(Invoice)
        .where(Invoice.converted_from_invoice_id.in_(invoice_ids))
        .values(converted_from_invoice_id=None)
    )
    await session.execute(delete(InvoiceItem).where(InvoiceItem.invoice_id.in_(invoice_ids)))
    await session.execute(delete(InvoiceEvent).where(InvoiceEvent.invoice_id.in_(invoice_ids)))
    await session.execute(delete(Invoice).where(invoice_filter))

    client_ids = select(Client.id).where(client_filter, ~remaining_invoice_exists)
    client_count = int(
        (await session.execute(select(func.count()).select_from(client_ids.subquery()))).scalar()
        or 0
    )
    # recurring_schedules.client_id is NOT NULL, so a purged client's schedules go too.
    await session.execute(
        delete(RecurringSchedule).where(RecurringSchedule.client_id.in_(client_ids))
    )
    await session.execute(delete(Client).where(Client.id.in_(client_ids)))

    pdfs_deleted = delete_invoice_pdf_files(doomed_pdfs)

    return {
        "invoices_deleted": invoice_count,
        "clients_deleted": client_count,
        "pdfs_deleted": pdfs_deleted,
    }


async def run_per_row(
    session: AsyncSession,
    model: type[_Row],
    row_ids: list[int],
    handle: Callable[[_Row], Awaitable[None]],
    on_error: Callable[[int, Exception], Awaitable[None]],
) -> None:
    """Apply ``handle`` to each id's freshly loaded row, isolating failures.

    Each row is re-fetched inside the loop because a rollback expires every
    loaded instance, and reading a stale one raises MissingGreenlet, which would
    abort the remaining rows. A failing row is rolled back and the sweep goes on.
    """
    for row_id in row_ids:
        row = await session.get(model, row_id)
        if row is None:
            continue
        try:
            await handle(row)
        except Exception as exc:
            await session.rollback()
            await on_error(row_id, exc)


async def lock_invoice(session: AsyncSession, invoice: Invoice) -> None:
    """Take SQLite's write lock and re-read the row, keeping the caller's pending edits.

    Two overlapping "mark paid" requests otherwise both read the full balance as due
    and each record a payment for it.
    """
    await session.flush()
    await session.execute(
        update(Invoice)
        .where(Invoice.id == invoice.id)
        # Changes nothing; updated_at is pinned so onupdate does not mark the PDF stale.
        .values(amount_paid=Invoice.amount_paid, updated_at=Invoice.updated_at)
        .execution_options(synchronize_session=False)
    )
    await session.refresh(invoice)
