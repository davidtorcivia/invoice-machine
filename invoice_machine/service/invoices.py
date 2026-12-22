"""Invoice-related service operations."""

import json
from datetime import date
from decimal import Decimal
from typing import Any

from sqlalchemy import and_, asc, delete, desc, func, not_, or_, select, update
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.sql.elements import ColumnElement

from invoice_machine.database import BusinessProfile, Client, Invoice, InvoiceItem, Payment
from invoice_machine.service.common import (
    calculate_due_date,
    generate_invoice_number,
    is_auto_invoice_number,
    line_item_total,
    normalize_line_items,
    normalize_tax_rate,
    normalize_unit_price,
    past_due_expr,
    quantize_money,
    quantize_quantity,
    recalculate_invoice_totals,
    resolve_currency,
    resolve_exchange_rate,
    resolve_payment_terms,
    snapshot_client_info,
    validate_document_fields,
)
from invoice_machine.service.events import (
    CONVERTED,
    CREATED,
    PAYMENT_DELETED,
    PAYMENT_RECORDED,
    STATUS_CHANGED,
    record_event,
)
from invoice_machine.service.payments import (
    paid_at_for,
    recalculate_invoice_payments,
    record_payment_event,
)
from invoice_machine.service.quote_responses import quote_terms, withdraw_outdated_response
from invoice_machine.service.reminders import business_today
from invoice_machine.utils import normalize_invoice_number_override, utc_now

_MARKED_PAID_NOTE = "Marked paid"
_MARKED_PAID_METHOD = "system_mark_paid"


async def _marked_paid_rows(session: AsyncSession, invoice: Invoice) -> list[Payment]:
    """The synthetic mark-paid payments, newest first."""
    rows = await session.execute(
        select(Payment)
        .where(Payment.invoice_id == invoice.id, Payment.method == _MARKED_PAID_METHOD)
        .order_by(Payment.id.desc())
    )
    return list(rows.scalars())


async def _lower_marked_paid(session: AsyncSession, invoice: Invoice) -> None:
    """Shrink mark-paid rows to a lowered total; real payments are never touched.

    A mark-paid row means "settled in full", so money above the new total was never
    received.
    """
    excess = quantize_money(invoice.amount_paid or 0) - quantize_money(invoice.total or 0)
    if excess <= 0:
        return
    for payment in await _marked_paid_rows(session, invoice):
        cut = min(excess, quantize_money(payment.amount))
        if cut == quantize_money(payment.amount):
            await record_payment_event(session, PAYMENT_DELETED, payment)
            await session.execute(delete(Payment).where(Payment.id == payment.id))
        else:
            payment.amount = quantize_money(payment.amount) - cut
        excess -= cut
        if excess <= 0:
            break
    await session.flush()


async def _sync_invoice_money(
    session: AsyncSession, invoice: Invoice, *, lower_marked_paid: bool = False
) -> None:
    """Recompute totals; resync paid/sent only when a payment ledger exists.

    ``lower_marked_paid`` is only safe when every line changes in one call. Saving
    600+400 as 400+600 one line at a time passes through 800, and a mark-paid row cut
    to that would leave the invoice 200 short.
    """
    await recalculate_invoice_totals(session, invoice)
    # An item edit that leaves the totals alone issues no UPDATE, so onupdate never
    # fires; the PDF freshness check needs updated_at to move.
    invoice.updated_at = utc_now()
    if invoice.amount_paid and invoice.amount_paid > 0:
        if lower_marked_paid:
            await _lower_marked_paid(session, invoice)
        await recalculate_invoice_payments(session, invoice)


async def _drop_marked_paid_placeholder(session: AsyncSession, invoice: Invoice) -> None:
    """Remove the synthetic row written by mark-paid so a revert actually un-pays."""
    for payment in await _marked_paid_rows(session, invoice):
        await record_payment_event(session, PAYMENT_DELETED, payment)
    await session.execute(
        delete(Payment).where(
            Payment.invoice_id == invoice.id,
            Payment.method == _MARKED_PAID_METHOD,
        )
    )
    await session.flush()
    await recalculate_invoice_payments(session, invoice)


# How many times to retry invoice-number allocation under a concurrent-create race.
_NUMBER_ALLOCATION_ATTEMPTS = 6


def _resolve_tax_settings(tax_enabled, tax_rate, tax_name, client, business):
    """Resolve tax settings by precedence: explicit argument, client, business default."""
    if tax_enabled is not None:
        use_tax_enabled = tax_enabled
    elif client and client.tax_enabled is not None:
        use_tax_enabled = bool(client.tax_enabled)
    else:
        use_tax_enabled = bool(business.default_tax_enabled)

    if tax_rate is not None:
        use_tax_rate = tax_rate
    elif client and client.tax_rate is not None:
        use_tax_rate = client.tax_rate
    else:
        use_tax_rate = business.default_tax_rate

    if tax_name is not None:
        use_tax_name = tax_name
    elif client and client.tax_name is not None:
        use_tax_name = client.tax_name
    else:
        use_tax_name = business.default_tax_name

    return use_tax_enabled, use_tax_rate, use_tax_name


def _invoice_column_values(
    business: BusinessProfile,
    client: Client | None,
    *,
    client_id,
    invoice_date,
    due_date,
    payment_terms_days,
    currency_code,
    notes,
    document_type,
    client_reference,
    show_payment_instructions,
    selected_payment_methods,
    tax_enabled,
    tax_rate,
    tax_name,
    exchange_rate,
    converted_from_invoice_id,
) -> dict:
    """Resolve every Invoice column except invoice_number, which the retry loop allocates."""
    use_tax_enabled, use_tax_rate, use_tax_name = _resolve_tax_settings(
        tax_enabled, tax_rate, tax_name, client, business
    )
    return {
        "client_id": client_id,
        "issue_date": invoice_date,
        "due_date": calculate_due_date(
            invoice_date, payment_terms_days, due_date, client, business
        ),
        "payment_terms_days": resolve_payment_terms(payment_terms_days, client, business),
        "currency_code": currency_code,
        "notes": notes,
        "status": "draft",
        "document_type": document_type,
        "client_reference": client_reference,
        "show_payment_instructions": 1 if show_payment_instructions else 0,
        "selected_payment_methods": selected_payment_methods,
        "tax_enabled": 1 if use_tax_enabled else 0,
        "tax_rate": use_tax_rate or Decimal("0.00"),
        "tax_name": use_tax_name or "Tax",
        # Capture the FX rate into the base currency at issue time so consolidated
        # reporting has a historically stable rate instead of today's.
        "exchange_rate": resolve_exchange_rate(business, currency_code, exchange_rate),
        "base_currency_code": business.default_currency_code or "USD",
        "converted_from_invoice_id": converted_from_invoice_id,
    }


async def _insert_with_unique_number(
    session: AsyncSession,
    *,
    fields: dict,
    client: Client | None,
    client_id: int | None,
    invoice_date: date,
    document_type: str,
    normalized_items: list[dict],
    commit: bool,
    invoice_number_override: str | None,
    converted_from_invoice_id: int | None,
    schedule_id: int | None,
) -> Invoice:
    """Allocate an invoice number and persist the invoice, retrying on a number collision."""
    override = invoice_number_override is not None
    override_number = (
        normalize_invoice_number_override(invoice_number_override) if override else None
    )
    attempts = 1 if override else _NUMBER_ALLOCATION_ATTEMPTS
    last_error: IntegrityError | None = None

    # Retry loop guards against the read-max-then-+1 numbering race: if a
    # concurrent create grabs the same number, the unique constraint fires
    # and we regenerate instead of returning a 500.
    for _attempt in range(attempts):
        invoice_number = override_number or await generate_invoice_number(
            session, invoice_date, document_type
        )
        invoice = Invoice(invoice_number=invoice_number, **fields)
        if client:
            snapshot_client_info(client, invoice)

        session.add(invoice)
        try:
            await _flush_invoice_with_items(session, invoice, normalized_items, commit, schedule_id)
        except IntegrityError as exc:
            await session.rollback()
            last_error = exc
            constraint = str(getattr(exc, "orig", exc))
            if converted_from_invoice_id is not None and "converted_from" in constraint:
                raise ValueError("Quote was already converted") from exc
            if override:
                raise ValueError(f"Invoice number '{override_number}' already exists") from exc
            if "invoice_number" not in constraint:
                raise
            # Re-resolve objects expired by the rollback before retrying.
            await BusinessProfile.get_or_create(session)
            client = await session.get(Client, client_id) if client_id else None
            continue

        await session.refresh(invoice)
        return invoice

    raise ValueError("Could not allocate a unique invoice number; please retry") from last_error


# Only these fields may be set via update_invoice(**kwargs). Computed money
# fields (subtotal/tax_amount/total) and identity fields are intentionally
# excluded so callers cannot desync totals from line items.
_UPDATABLE_KWARGS = {
    "payment_terms_days",
    "client_reference",
    "show_payment_instructions",
    "selected_payment_methods",
    "tax_enabled",
    "tax_rate",
    "tax_name",
    "document_type",
    "client_id",
    "exchange_rate",
}


def _apply_update_kwargs(invoice: Invoice, kwargs: dict) -> tuple[bool, bool]:
    """Apply allow-listed kwargs; report whether tax fields or document_type changed."""
    validate_document_fields(
        kwargs.get("payment_terms_days"), kwargs.get("tax_rate"), kwargs.get("document_type")
    )
    if kwargs.get("tax_rate") is not None:
        kwargs = {**kwargs, "tax_rate": normalize_tax_rate(kwargs["tax_rate"])}
    tax_fields_changed = False
    doc_type_changed = False
    for key, value in kwargs.items():
        if key == "invoice_number" and value is not None:
            # Explicit custom number; normalize and treat as an override.
            invoice.invoice_number = normalize_invoice_number_override(str(value))
            continue
        if key not in _UPDATABLE_KWARGS or value is None:
            continue
        if key in ("tax_enabled", "tax_rate") and getattr(invoice, key) != value:
            tax_fields_changed = True
        if key == "document_type" and value != invoice.document_type:
            if (
                invoice.status == "paid"
                or (invoice.amount_paid or 0) > 0
                or invoice.converted_to_invoice_id
                or invoice.converted_from_invoice_id
            ):
                raise ValueError(
                    "Cannot change the document type of a paid, partially paid, "
                    "or converted document"
                )
            doc_type_changed = True
        setattr(invoice, key, value)
    return tax_fields_changed, doc_type_changed


async def _apply_dates_and_number(
    session: AsyncSession,
    invoice: Invoice,
    issue_date: date | None,
    due_date: date | None,
    doc_type_changed: bool,
    client: Client | None,
    business: BusinessProfile,
    *,
    terms_requested: bool,
    due_was_derived: bool,
) -> None:
    today = await business_today(session)
    previous_due = invoice.due_date
    date_changed = False
    if issue_date is not None and issue_date != invoice.issue_date:
        date_changed = True
        invoice.issue_date = issue_date
        # An agreed due date survives, unless it would now fall before the issue date.
        if not due_date and (
            terms_requested
            or due_was_derived
            or invoice.due_date is None
            or invoice.due_date < issue_date
        ):
            invoice.due_date = calculate_due_date(
                issue_date, invoice.payment_terms_days, None, client, business
            )

    # Regenerate the auto-number when the date or document type changes, but
    # NEVER overwrite a manual/custom invoice number.
    if (date_changed or doc_type_changed) and is_auto_invoice_number(invoice.invoice_number):
        invoice.invoice_number = await generate_invoice_number(
            session, invoice.issue_date, invoice.document_type
        )

    if due_date:
        invoice.due_date = due_date

    if invoice.due_date == previous_due or invoice.due_date is None:
        return

    # Only a moved due date clears overdue; a status set by hand is left alone.
    if invoice.status == "overdue" and invoice.due_date >= today:
        invoice.status = "sent"

    # A new due date restarts the reminders. Offsets already behind the new date stay
    # marked, or the client would get one the moment the date moved.
    elapsed = (today - invoice.due_date).days
    still_sent = [offset for offset in invoice.reminders_sent_list if offset <= elapsed]
    invoice.reminders_sent = json.dumps(still_sent) if still_sent else None


async def _lock_invoice(session: AsyncSession, invoice: Invoice) -> None:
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


async def _record_status_change(
    session: AsyncSession, invoice_id: int, previous: str, status: str
) -> None:
    if status != previous:
        # A dict because "from" is a Python keyword.
        detail: dict[str, Any] = {"from": previous, "to": status}
        await record_event(session, invoice_id, STATUS_CHANGED, **detail)


async def apply_status(session: AsyncSession, invoice: Invoice, status: str) -> None:
    """Move an invoice to a status at the owner's request, and log the change."""
    await _lock_invoice(session, invoice)
    previous = invoice.status
    await _transition(session, invoice, status)
    await _record_status_change(session, invoice.id, previous, invoice.status)


async def _transition(session: AsyncSession, invoice: Invoice, status: str) -> None:
    valid_statuses = ["draft", "sent", "paid", "overdue", "cancelled"]
    if status not in valid_statuses:
        raise ValueError(f"Invalid status. Must be one of: {valid_statuses}")
    if status == "paid" and getattr(invoice, "document_type", "invoice") == "quote":
        raise ValueError("Cannot mark a quote as paid. Convert it to an invoice first.")
    if status == "paid" and invoice.status != "paid":
        today = await business_today(session)
        remaining = invoice.amount_due
        if remaining > 0:
            payment = Payment(
                invoice_id=invoice.id,
                amount=remaining,
                currency_code=invoice.currency_code,
                payment_date=today,
                method=_MARKED_PAID_METHOD,
                notes=_MARKED_PAID_NOTE,
            )
            session.add(payment)
            await session.flush()
            await record_payment_event(session, PAYMENT_RECORDED, payment)
        invoice.status = "paid"
        # Also with nothing left to add: paid_at must follow the payments on record,
        # not the day someone clicked. A zero total has no payments to follow.
        if (invoice.total or 0) > 0:
            await recalculate_invoice_payments(session, invoice)
        if invoice.paid_at is None:
            invoice.paid_at = paid_at_for(today)
    else:
        if status != "paid" and invoice.status == "paid":
            await _drop_marked_paid_placeholder(session, invoice)
            invoice.paid_at = None
        leaving_draft = invoice.status == "draft" and status != "draft"
        invoice.status = status
        # Payments never promote a draft, so settle one paid while still a draft.
        if leaving_draft and (invoice.amount_paid or 0) > 0:
            await recalculate_invoice_payments(session, invoice)


async def _flush_invoice_with_items(
    session: AsyncSession,
    invoice: Invoice,
    normalized_items: list[dict],
    commit: bool,
    schedule_id: int | None,
) -> None:
    await session.flush()
    if normalized_items:
        session.add_all(InvoiceItem(invoice_id=invoice.id, **item) for item in normalized_items)
        await session.flush()
    await recalculate_invoice_totals(session, invoice)
    await record_event(session, invoice.id, CREATED, schedule_id=schedule_id)
    if commit:
        await session.commit()
    else:
        await session.flush()


def _normalize_replacement_items(invoice: Invoice, items: list[dict]) -> list[dict]:
    """Validate a full replacement list; each result carries the "id" it updates, or None.

    A known line keeps the stored value of any field its entry leaves out, so an
    omitted unit_type cannot turn hours into units.
    """
    stored = {item.id: item for item in invoice.items}
    ids = [item.get("id") for item in items]
    known = [item_id for item_id in ids if item_id is not None]
    for item_id in known:
        if item_id not in stored:
            raise ValueError(f"Line item {item_id} is not on this invoice")
    if len(set(known)) != len(known):
        raise ValueError("The same line item is listed twice")

    merged = []
    for item_id, item in zip(ids, items, strict=True):
        current = stored.get(item_id) if item_id is not None else None
        defaults = (
            {
                "description": current.description,
                "quantity": current.quantity,
                "unit_type": current.unit_type,
                "unit_price": current.unit_price,
            }
            if current is not None
            else {}
        )
        merged.append(defaults | {key: value for key, value in item.items() if value is not None})
    normalized = normalize_line_items(merged, invoice.currency_code)
    return [{**fields, "id": item_id} for item_id, fields in zip(ids, normalized, strict=True)]


async def _replace_items(session: AsyncSession, invoice: Invoice, items: list[dict]) -> None:
    """Make the invoice's lines exactly ``items``, as _normalize_replacement_items returns them."""
    stored = {item.id: item for item in invoice.items}
    for item in items:
        fields = {key: value for key, value in item.items() if key != "id"}
        current = stored.pop(item["id"], None)
        if current is None:
            session.add(InvoiceItem(invoice_id=invoice.id, **fields))
        else:
            for key, value in fields.items():
                setattr(current, key, value)
    for dropped in stored.values():
        await session.delete(dropped)
    await session.flush()


def _copied_fields(source: Invoice) -> dict:
    """create_invoice arguments a new document takes from the one it is made from."""
    return {
        "client_id": source.client_id,
        "currency_code": source.currency_code,
        "notes": source.notes,
        "show_payment_instructions": bool(source.show_payment_instructions),
        "selected_payment_methods": source.selected_payment_methods,
        # The tax snapshot, not today's defaults: a converted quote must bill what the
        # client accepted, and a copy must match the document it was copied from.
        "tax_enabled": bool(source.tax_enabled),
        "tax_rate": source.tax_rate,
        "tax_name": source.tax_name,
        "items": [
            {
                "description": item.description,
                "quantity": item.quantity,
                "unit_type": item.unit_type,
                "unit_price": item.unit_price,
                "sort_order": item.sort_order,
            }
            for item in source.items
        ],
    }


def _invoice_filters(
    today: date,
    status: str | None,
    document_type: str | None,
    client_id: int | None,
    from_date: date | None,
    to_date: date | None,
    include_deleted: bool,
) -> list[ColumnElement[bool]]:
    conditions: list[ColumnElement[bool]] = []
    if not include_deleted:
        conditions.append(Invoice.deleted_at.is_(None))
    # The sweep marks invoices overdue once a day, so between runs the stored status
    # lags the date. Filter by what is_overdue shows, not by the stored value.
    if status == "overdue":
        conditions.append(or_(Invoice.status == "overdue", past_due_expr(today)))
    elif status == "sent":
        conditions.extend([Invoice.status == "sent", not_(past_due_expr(today))])
    elif status:
        conditions.append(Invoice.status == status)
    if document_type:
        conditions.append(Invoice.document_type == document_type)
    if client_id:
        conditions.append(Invoice.client_id == client_id)
    if from_date:
        conditions.append(Invoice.issue_date >= from_date)
    if to_date:
        conditions.append(Invoice.issue_date <= to_date)
    return conditions


_BULK_TRANSITIONS = {
    "mark_sent": ["draft"],
    "mark_paid": ["sent", "overdue"],
    "delete": ["draft", "sent", "paid", "overdue", "cancelled"],
}


def _validate_bulk_targets(
    action: str, invoice_ids: list[int], invoices: dict[int, Invoice]
) -> tuple[list[int], list[dict]]:
    """Split the requested ids into those the action may apply to and per-id errors."""
    valid_ids = []
    errors = []
    for invoice_id in invoice_ids:
        if invoice_id not in invoices:
            errors.append({"id": invoice_id, "reason": "Invoice not found or deleted"})
            continue

        invoice = invoices[invoice_id]
        if action == "mark_paid" and getattr(invoice, "document_type", "invoice") == "quote":
            errors.append(
                {
                    "id": invoice_id,
                    "reason": "Cannot mark a quote as paid. Convert it to an invoice first.",
                }
            )
            continue
        if invoice.status not in _BULK_TRANSITIONS[action]:
            errors.append(
                {
                    "id": invoice_id,
                    "reason": f"Invalid status transition: {invoice.status} cannot be {action.replace('_', ' ')}",
                }
            )
            continue

        valid_ids.append(invoice_id)
    return valid_ids, errors


class InvoiceService:
    """Service for invoice operations."""

    @staticmethod
    async def list_invoices(
        session: AsyncSession,
        status: str | None = None,
        document_type: str | None = None,
        client_id: int | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        include_deleted: bool = False,
        sort_by: str = "created_at",
        sort_dir: str = "desc",
        limit: int = 50,
        offset: int = 0,
    ) -> list[Invoice]:
        """List invoices with filters, sorting, and pagination controls.

        ``status="overdue"`` includes sent invoices already past due, and "sent"
        leaves them out, whether or not the daily sweep has marked them yet.
        """
        query = select(Invoice).where(
            *_invoice_filters(
                await business_today(session),
                status,
                document_type,
                client_id,
                from_date,
                to_date,
                include_deleted,
            )
        )

        sort_columns = {
            "created_at": Invoice.created_at,
            "issue_date": Invoice.issue_date,
            "due_date": Invoice.due_date,
            "invoice_number": Invoice.invoice_number,
            "total": Invoice.total,
            "status": Invoice.status,
            "client": func.coalesce(Invoice.client_business, Invoice.client_name, ""),
        }
        sort_column = sort_columns.get((sort_by or "").lower(), Invoice.created_at)
        order_expr = asc(sort_column) if (sort_dir or "").lower() == "asc" else desc(sort_column)

        safe_limit = max(1, min(int(limit), 500))
        safe_offset = max(0, int(offset))

        result = await session.execute(
            query.order_by(order_expr, Invoice.id.desc()).offset(safe_offset).limit(safe_limit)
        )
        return list(result.scalars().all())

    @staticmethod
    async def list_invoices_paginated(
        session: AsyncSession,
        status: str | None = None,
        document_type: str | None = None,
        client_id: int | None = None,
        from_date: date | None = None,
        to_date: date | None = None,
        include_deleted: bool = False,
        sort_by: str = "created_at",
        sort_dir: str = "desc",
        page: int = 1,
        per_page: int = 25,
    ) -> tuple[list[Invoice], int]:
        """List invoices with pagination metadata."""
        conditions = _invoice_filters(
            await business_today(session),
            status,
            document_type,
            client_id,
            from_date,
            to_date,
            include_deleted,
        )
        total = int(
            (await session.execute(select(func.count(Invoice.id)).where(*conditions))).scalar() or 0
        )

        safe_page = max(1, int(page))
        safe_per_page = max(1, min(int(per_page), 100))
        offset = (safe_page - 1) * safe_per_page

        invoices = await InvoiceService.list_invoices(
            session,
            status=status,
            document_type=document_type,
            client_id=client_id,
            from_date=from_date,
            to_date=to_date,
            include_deleted=include_deleted,
            sort_by=sort_by,
            sort_dir=sort_dir,
            limit=safe_per_page,
            offset=offset,
        )
        return invoices, total

    @staticmethod
    async def get_invoice(
        session: AsyncSession, invoice_id: int, *, include_deleted: bool = False
    ) -> Invoice | None:
        """Get an invoice by ID. Trashed invoices are hidden unless requested."""
        invoice = await session.get(Invoice, invoice_id)
        if invoice is None:
            return None
        if invoice.deleted_at is not None and not include_deleted:
            return None
        return invoice

    @staticmethod
    async def create_invoice(
        session: AsyncSession,
        client_id: int | None = None,
        issue_date: date | None = None,
        due_date: date | None = None,
        payment_terms_days: int | None = None,
        currency_code: str | None = None,
        notes: str | None = None,
        items: list[dict] | None = None,
        document_type: str = "invoice",
        client_reference: str | None = None,
        show_payment_instructions: bool = True,
        selected_payment_methods: str | None = None,
        invoice_number_override: str | None = None,
        tax_enabled: bool | int | None = None,
        tax_rate: Decimal | None = None,
        tax_name: str | None = None,
        exchange_rate: Decimal | None = None,
        converted_from_invoice_id: int | None = None,
        *,
        schedule_id: int | None = None,
        from_stored: bool = False,
        commit: bool = True,
    ) -> Invoice:
        """Create a new invoice or quote, including optional line items.

        An omitted currency is the client's, then the business default.

        ``from_stored`` marks prices and currency copied from a saved schedule or
        quote. They may predate today's input rules, so they are rounded or kept
        rather than refused: one old price must not stop the nightly run.

        ``schedule_id`` is only logged, so a draft nobody typed can be pointed out.
        """
        business = await BusinessProfile.get_or_create(session)

        validate_document_fields(payment_terms_days, tax_rate, document_type)
        tax_rate = normalize_tax_rate(tax_rate)

        client = await session.get(Client, client_id) if client_id is not None else None
        if client_id is not None and client is None:
            raise ValueError(f"Client {client_id} not found")

        try:
            currency_code = resolve_currency(currency_code, client, business)
        except ValueError:
            if not (from_stored and currency_code):
                raise

        invoice_date = issue_date or await business_today(session)

        # Validate/normalize line items up front so a failure doesn't leave a
        # half-built invoice, and so string/float quantities (e.g. from MCP) are
        # coerced rather than crashing mid-build.
        normalized_items = normalize_line_items(items, currency_code, round_prices=from_stored)

        fields = _invoice_column_values(
            business,
            client,
            client_id=client_id,
            invoice_date=invoice_date,
            due_date=due_date,
            payment_terms_days=payment_terms_days,
            currency_code=currency_code,
            notes=notes,
            document_type=document_type,
            client_reference=client_reference,
            show_payment_instructions=show_payment_instructions,
            selected_payment_methods=selected_payment_methods,
            tax_enabled=tax_enabled,
            tax_rate=tax_rate,
            tax_name=tax_name,
            exchange_rate=exchange_rate,
            converted_from_invoice_id=converted_from_invoice_id,
        )

        return await _insert_with_unique_number(
            session,
            fields=fields,
            client=client,
            client_id=client_id,
            invoice_date=invoice_date,
            document_type=document_type,
            normalized_items=normalized_items,
            commit=commit,
            invoice_number_override=invoice_number_override,
            converted_from_invoice_id=converted_from_invoice_id,
            schedule_id=schedule_id,
        )

    @staticmethod
    async def update_invoice(
        session: AsyncSession,
        invoice_id: int,
        issue_date: date | None = None,
        due_date: date | None = None,
        status: str | None = None,
        notes: str | None = None,
        items: list[dict] | None = None,
        **kwargs,
    ) -> Invoice | None:
        """Update an invoice in one transaction.

        ``items`` is the full list of lines: an entry with an ``id`` updates that
        line, one without creates a line, and stored lines missing from the list are
        deleted. None leaves the lines alone.
        """
        invoice = await InvoiceService.get_invoice(session, invoice_id)
        if not invoice:
            return None

        # Before the lock: creating the profile commits, which would release it.
        business = await BusinessProfile.get_or_create(session)
        await _lock_invoice(session, invoice)

        replacement = _normalize_replacement_items(invoice, items) if items is not None else None
        original_client_id = invoice.client_id
        previous_status = invoice.status
        terms_before = await quote_terms(session, invoice)
        # Read before the kwargs overwrite the terms.
        due_was_derived = (
            invoice.due_date is not None
            and (invoice.due_date - invoice.issue_date).days == invoice.payment_terms_days
        )

        tax_fields_changed, doc_type_changed = _apply_update_kwargs(invoice, kwargs)

        if kwargs.get("exchange_rate") is not None:
            # A rate entered now converts into today's base currency.
            invoice.base_currency_code = business.default_currency_code or "USD"

        # Load the client *after* kwargs so a client_id reassignment resolves the
        # new client (for due-date terms and the snapshot below).
        client = await session.get(Client, invoice.client_id) if invoice.client_id else None
        client_changed = invoice.client_id != original_client_id

        await _apply_dates_and_number(
            session,
            invoice,
            issue_date,
            due_date,
            doc_type_changed,
            client,
            business,
            terms_requested=kwargs.get("payment_terms_days") is not None,
            due_was_derived=due_was_derived,
        )

        # Read before the flush: a rollback expires the instance and reading
        # invoice_number afterwards would raise MissingGreenlet.
        number = invoice.invoice_number
        try:
            await session.flush()
        except IntegrityError as exc:
            # invoice_number is UNIQUE: a custom number that collides (or an
            # auto-number regenerated into an existing slot) is caller error, not
            # a server fault.
            await session.rollback()
            raise ValueError(f"Invoice number '{number}' already exists") from exc

        # Un-paying drops the mark-paid row before totals move; paying settles the
        # resynced total rather than the old one.
        if status and status != "paid":
            await _transition(session, invoice, status)
        if replacement is not None:
            await _replace_items(session, invoice, replacement)
        if replacement is not None or tax_fields_changed:
            await _sync_invoice_money(session, invoice, lower_marked_paid=replacement is not None)
        if status == "paid":
            await _transition(session, invoice, status)
        await _record_status_change(session, invoice.id, previous_status, invoice.status)
        await withdraw_outdated_response(session, invoice, terms_before)

        if notes is not None:
            invoice.notes = notes

        # Re-snapshot only when the client was reassigned; otherwise the invoice
        # keeps the details captured at creation, so editing a client record (or
        # merely marking an old invoice paid) never rewrites historical documents.
        if client and client_changed:
            snapshot_client_info(client, invoice)

        invoice.updated_at = utc_now()
        await session.commit()
        await session.refresh(invoice)
        return invoice

    @staticmethod
    async def convert_quote_to_invoice(
        session: AsyncSession,
        quote_id: int,
        issue_date: date | None = None,
        payment_terms_days: int | None = None,
        invoice_number_override: str | None = None,
    ) -> Invoice | None:
        """Create an invoice from an accepted quote, keeping both documents.

        The quote is preserved verbatim (it is the document the client agreed to)
        and the two are linked via converted_to/converted_from.

        Returns None if the quote does not exist; raises ValueError if the source
        is not a quote or has already been converted.
        """
        quote = await InvoiceService.get_invoice(session, quote_id)
        if quote is None:
            return None

        if quote.document_type != "quote":
            raise ValueError("Only quotes can be converted to invoices")
        if quote.converted_to_invoice_id:
            raise ValueError(
                f"Quote {quote.invoice_number} was already converted to invoice "
                f"{quote.converted_to_invoice_id}"
            )

        # The quote's rate converts into the base currency of its day.
        base = (await BusinessProfile.get_or_create(session)).default_currency_code or "USD"
        same_base = (quote.base_currency_code or "").upper() == base.upper()

        invoice = await InvoiceService.create_invoice(
            session,
            **_copied_fields(quote),
            issue_date=issue_date,
            payment_terms_days=(
                payment_terms_days if payment_terms_days is not None else quote.payment_terms_days
            ),
            document_type="invoice",
            client_reference=quote.client_reference,
            invoice_number_override=invoice_number_override,
            exchange_rate=quote.exchange_rate if same_base else None,
            converted_from_invoice_id=quote.id,
            from_stored=True,
            commit=False,
        )

        quote.converted_to_invoice_id = invoice.id
        quote.updated_at = utc_now()
        await record_event(
            session,
            quote.id,
            CONVERTED,
            invoice_id=invoice.id,
            invoice_number=invoice.invoice_number,
        )
        await session.commit()
        await session.refresh(invoice)
        return invoice

    @staticmethod
    async def duplicate_invoice(
        session: AsyncSession, invoice_id: int, issue_date: date | None = None
    ) -> Invoice | None:
        """Create a draft like an existing invoice or quote, dated today by default.

        The client reference stays behind: a purchase order usually covers one job, and
        a bill quoting a spent one is refused or booked against the wrong order.

        Returns None if the source does not exist; raises ValueError if its client is
        in the trash.
        """
        source = await InvoiceService.get_invoice(session, invoice_id)
        if source is None:
            return None
        if source.client_id is not None:
            client = await session.get(Client, source.client_id)
            if client is not None and client.deleted_at is not None:
                raise ValueError(
                    f"{client.display_name} is in the trash. Restore the client first, "
                    f"then duplicate {source.invoice_number}."
                )

        return await InvoiceService.create_invoice(
            session,
            **_copied_fields(source),
            issue_date=issue_date,
            payment_terms_days=source.payment_terms_days,
            document_type=source.document_type,
            from_stored=True,
        )

    @staticmethod
    async def delete_invoice(session: AsyncSession, invoice_id: int) -> bool:
        """Soft delete an invoice."""
        invoice = await InvoiceService.get_invoice(session, invoice_id)
        if not invoice:
            return False

        invoice.deleted_at = utc_now()
        invoice.updated_at = utc_now()
        await session.commit()
        return True

    @staticmethod
    async def restore_invoice(session: AsyncSession, invoice_id: int) -> bool:
        """Restore a soft-deleted invoice."""
        result = await session.execute(
            select(Invoice).where(and_(Invoice.id == invoice_id, Invoice.deleted_at.is_not(None)))
        )
        invoice = result.scalar_one_or_none()
        if not invoice:
            return False

        invoice.deleted_at = None
        invoice.updated_at = utc_now()
        await session.commit()
        return True

    @staticmethod
    async def add_item(
        session: AsyncSession,
        invoice_id: int,
        description: str,
        quantity: Decimal | int | float | str = 1,
        unit_price: Decimal | float | str = 0,
        sort_order: int = 0,
        unit_type: str = "qty",
    ) -> InvoiceItem | None:
        """Add a line item to an invoice. Returns None if the invoice is missing."""
        quantity = quantize_quantity(quantity)

        unit_price = normalize_unit_price(unit_price)

        valid_unit_types = ["qty", "hours"]
        if unit_type not in valid_unit_types:
            raise ValueError(f"Invalid unit type. Must be one of: {valid_unit_types}")

        # Resolve the parent first: inserting against a missing invoice_id would
        # trip the foreign key and surface as a 500 instead of a clean 404.
        invoice = await session.get(Invoice, invoice_id)
        if invoice is None or invoice.deleted_at is not None:
            return None
        terms_before = await quote_terms(session, invoice)

        item = InvoiceItem(
            invoice_id=invoice_id,
            description=description,
            quantity=quantity,
            unit_type=unit_type,
            unit_price=unit_price,
            total=line_item_total(unit_price, quantity, invoice.currency_code),
            sort_order=sort_order,
        )
        session.add(item)
        await session.flush()

        await _sync_invoice_money(session, invoice)
        await withdraw_outdated_response(session, invoice, terms_before)

        await session.commit()
        await session.refresh(item)
        return item

    @staticmethod
    async def update_item(
        session: AsyncSession,
        item_id: int,
        description: str | None = None,
        quantity: Decimal | int | float | str | None = None,
        unit_price: Decimal | float | str | None = None,
        sort_order: int | None = None,
        unit_type: str | None = None,
        invoice_id: int | None = None,
    ) -> InvoiceItem | None:
        """Update a line item and keep parent invoice totals in sync."""
        item = await session.get(InvoiceItem, item_id)
        # An item on another invoice is not found on this one.
        if not item or (invoice_id is not None and item.invoice_id != invoice_id):
            return None
        if quantity is not None:
            quantity = quantize_quantity(quantity)
        if unit_price is not None:
            unit_price = normalize_unit_price(unit_price)
        if unit_type is not None:
            valid_unit_types = ["qty", "hours"]
            if unit_type not in valid_unit_types:
                raise ValueError(f"Invalid unit type. Must be one of: {valid_unit_types}")

        invoice = await session.get(Invoice, item.invoice_id)
        terms_before = await quote_terms(session, invoice) if invoice else None

        if description is not None:
            item.description = description
        if quantity is not None:
            item.quantity = quantity
        if unit_price is not None:
            item.unit_price = unit_price
        if sort_order is not None:
            item.sort_order = sort_order
        if unit_type is not None:
            item.unit_type = unit_type

        if invoice is not None:
            item.total = line_item_total(item.unit_price, item.quantity, invoice.currency_code)
            await _sync_invoice_money(session, invoice)
            await withdraw_outdated_response(session, invoice, terms_before)

        await session.commit()
        await session.refresh(item)
        return item

    @staticmethod
    async def remove_item(
        session: AsyncSession,
        item_id: int,
        invoice_id: int | None = None,
    ) -> bool:
        """Remove a line item and keep parent invoice totals in sync."""
        item = await session.get(InvoiceItem, item_id)
        if not item or (invoice_id is not None and item.invoice_id != invoice_id):
            return False

        invoice = await session.get(Invoice, item.invoice_id)
        terms_before = await quote_terms(session, invoice) if invoice else None
        await session.delete(item)

        if invoice:
            await _sync_invoice_money(session, invoice)
            await withdraw_outdated_response(session, invoice, terms_before)

        await session.commit()
        return True

    @staticmethod
    async def update_overdue_invoices(session: AsyncSession) -> int:
        """Mark sent invoices as overdue when due_date has passed."""
        today = await business_today(session)
        result = await session.execute(
            update(Invoice)
            .where(past_due_expr(today), Invoice.deleted_at.is_(None))
            .values(status="overdue", updated_at=utc_now())
            .returning(Invoice.id)
        )
        marked = list(result.scalars())
        for invoice_id in marked:
            await _record_status_change(session, invoice_id, "sent", "overdue")
        await session.commit()
        return len(marked)

    @staticmethod
    async def bulk_action(
        session: AsyncSession,
        action: str,
        invoice_ids: list[int],
    ) -> dict:
        """Execute a bulk action on multiple invoices with validation."""
        if action not in _BULK_TRANSITIONS:
            return {
                "action": action,
                "total_requested": len(invoice_ids),
                "successful": 0,
                "failed": len(invoice_ids),
                "errors": [
                    {"id": invoice_id, "reason": "Invalid action"} for invoice_id in invoice_ids
                ],
            }

        result = await session.execute(
            select(Invoice).where(and_(Invoice.id.in_(invoice_ids), Invoice.deleted_at.is_(None)))
        )
        invoices = {invoice.id: invoice for invoice in result.scalars().all()}

        valid_ids, errors = _validate_bulk_targets(action, invoice_ids, invoices)

        successful = 0
        if valid_ids:
            now = utc_now()
            if action == "mark_sent":
                for invoice_id in valid_ids:
                    await apply_status(session, invoices[invoice_id], "sent")
                    invoices[invoice_id].updated_at = now
            elif action == "mark_paid":
                for invoice_id in valid_ids:
                    await apply_status(session, invoices[invoice_id], "paid")
            else:
                await session.execute(
                    update(Invoice)
                    .where(Invoice.id.in_(valid_ids))
                    .values(deleted_at=now, updated_at=now)
                )
            successful = len(valid_ids)
            await session.commit()

        return {
            "action": action,
            "total_requested": len(invoice_ids),
            "successful": successful,
            "failed": len(errors),
            "errors": errors,
        }
