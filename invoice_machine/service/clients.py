"""Client-related service operations."""

from decimal import Decimal

from sqlalchemy import and_, asc, case, desc, func, or_, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import BusinessProfile, Client, Invoice, RecurringSchedule
from invoice_machine.email import sanitize_recipients
from invoice_machine.service.common import (
    BILLED_STATUSES,
    OWED_STATUSES,
    amount_due_expr,
    normalize_currency_code,
    normalize_tax_rate,
    quantize_money,
    validate_document_fields,
)
from invoice_machine.service.recurring import RecurringService
from invoice_machine.service.reminders import business_now
from invoice_machine.utils import utc_now


def _client_stats_query(client_id: int | None):
    """Per-client, per-currency invoice aggregates; one row per client and currency."""
    query = (
        select(
            Client.id,
            Client.name,
            Client.business_name,
            Client.email,
            Invoice.currency_code.label("currency"),
            func.coalesce(
                func.sum(case((Invoice.status.in_(BILLED_STATUSES), Invoice.total), else_=0)),
                0,
            ).label("total_invoiced"),
            # Money received, partial payments included, not the total of settled invoices.
            func.coalesce(
                func.sum(
                    case(
                        (
                            Invoice.status.in_(BILLED_STATUSES),
                            func.coalesce(Invoice.amount_paid, 0),
                        ),
                        else_=0,
                    )
                ),
                0,
            ).label("total_paid"),
            func.coalesce(
                func.sum(case((Invoice.status.in_(OWED_STATUSES), amount_due_expr()), else_=0)),
                0,
            ).label("total_outstanding"),
            func.count(Invoice.id).label("invoice_count"),
            func.coalesce(
                func.sum(case((Invoice.status.in_(BILLED_STATUSES), 1), else_=0)), 0
            ).label("billed_invoice_count"),
            func.coalesce(func.sum(case((Invoice.status == "paid", 1), else_=0)), 0).label(
                "paid_invoice_count"
            ),
            func.min(Invoice.issue_date).label("first_invoice"),
            func.max(Invoice.issue_date).label("last_invoice"),
        )
        .outerjoin(
            Invoice,
            and_(
                Invoice.client_id == Client.id,
                Invoice.document_type == "invoice",
                Invoice.deleted_at.is_(None),
            ),
        )
        .group_by(Client.id, Invoice.currency_code)
    )

    # A client asked for by id is reported even from the trash, like get_client.
    if client_id:
        query = query.where(Client.id == client_id)
    else:
        query = query.where(Client.deleted_at.is_(None))
    return query


def _set_headline_currency(entry: dict, default_cur: str) -> None:
    """Pick the client's dominant currency and copy its totals to the top level."""
    by_currency = entry["by_currency"]
    if by_currency:
        dominant = (
            default_cur
            if default_cur in by_currency
            else max(by_currency, key=lambda c: by_currency[c]["invoice_count"])
        )
    else:
        dominant = default_cur
    entry["currency"] = dominant
    totals = by_currency.get(dominant, {})
    for name in ("invoiced", "paid", "outstanding"):
        entry[f"total_{name}"] = Decimal(totals.get(name, "0.00"))


def _validate_email(value: str | None) -> None:
    """Refuse an address no invoice could be sent to, while someone is there to fix it."""
    if value and value.strip():
        sanitize_recipients(value)


class ClientService:
    """Service for client operations."""

    @staticmethod
    async def get_client_invoice_stats(
        session: AsyncSession,
        client_id: int | None = None,
        limit: int = 100,
    ) -> list[dict]:
        """Get aggregated invoice statistics for clients in a single query.

        Money is grouped per currency (never summed across currencies). Each
        client's headline ``total_invoiced``/``total_paid``/``total_outstanding``
        are reported in the client's dominant currency, with a full
        ``by_currency`` breakdown.
        """
        profile = await BusinessProfile.get(session)
        default_cur = (profile.default_currency_code if profile else None) or "USD"

        rows = (await session.execute(_client_stats_query(client_id))).all()

        clients: dict[int, dict] = {}
        for row in rows:
            entry = clients.setdefault(
                row.id,
                {
                    "client_id": row.id,
                    "name": row.business_name or row.name or "Unknown",
                    "email": row.email,
                    "by_currency": {},
                    "invoice_count": 0,
                    "paid_invoice_count": 0,
                    "first_invoice": None,
                    "last_invoice": None,
                },
            )

            # Track overall first/last across all currencies.
            if row.first_invoice and (
                entry["first_invoice"] is None or row.first_invoice < entry["first_invoice"]
            ):
                entry["first_invoice"] = row.first_invoice
            if row.last_invoice and (
                entry["last_invoice"] is None or row.last_invoice > entry["last_invoice"]
            ):
                entry["last_invoice"] = row.last_invoice

            # currency is NULL only for clients with no invoices (outer join).
            if row.currency is not None:
                invoiced = quantize_money(row.total_invoiced)
                paid = quantize_money(row.total_paid)
                entry["by_currency"][row.currency] = {
                    "invoiced": str(invoiced),
                    "paid": str(paid),
                    "outstanding": str(quantize_money(row.total_outstanding)),
                    "invoice_count": row.invoice_count or 0,
                    "billed_invoice_count": row.billed_invoice_count or 0,
                    "paid_invoice_count": row.paid_invoice_count or 0,
                }
                entry["invoice_count"] += row.invoice_count or 0
                entry["paid_invoice_count"] += row.paid_invoice_count or 0

        for entry in clients.values():
            _set_headline_currency(entry, default_cur)

        ordered = sorted(
            clients.values(),
            key=lambda c: (c["total_paid"], c["client_id"]),
            reverse=True,
        )
        return ordered[:limit]

    @staticmethod
    async def list_clients(
        session: AsyncSession,
        search: str | None = None,
        include_deleted: bool = False,
    ) -> list[Client]:
        """List clients with optional soft-deleted records and search filtering."""
        query = select(Client)

        if not include_deleted:
            query = query.where(Client.deleted_at.is_(None))

        if search:
            search_term = f"%{search}%"
            query = query.where(
                (Client.name.ilike(search_term)) | (Client.business_name.ilike(search_term))
            )

        result = await session.execute(query.order_by(Client.created_at.desc()))
        return list(result.scalars().all())

    _SORT_COLUMNS = {  # noqa: RUF012
        "created_at": Client.created_at,
        "updated_at": Client.updated_at,
        "name": func.coalesce(Client.business_name, Client.name, ""),
        "city": Client.city,
        "payment_terms": Client.payment_terms_days,
    }

    @staticmethod
    async def list_clients_paginated(
        session: AsyncSession,
        search: str | None = None,
        include_deleted: bool = False,
        sort_by: str = "created_at",
        sort_dir: str = "desc",
        page: int = 1,
        per_page: int = 24,
    ) -> tuple[list[Client], int]:
        """List clients with server-side search, sorting, and pagination."""
        conditions = []
        if not include_deleted:
            conditions.append(Client.deleted_at.is_(None))
        if search:
            term = f"%{search}%"
            conditions.append(or_(Client.name.ilike(term), Client.business_name.ilike(term)))

        count_query = select(func.count(Client.id))
        if conditions:
            count_query = count_query.where(*conditions)
        total = int((await session.execute(count_query)).scalar() or 0)

        sort_column = ClientService._SORT_COLUMNS.get((sort_by or "").lower(), Client.created_at)
        order_expr = asc(sort_column) if (sort_dir or "").lower() == "asc" else desc(sort_column)

        safe_page = max(1, int(page))
        safe_per_page = max(1, min(int(per_page), 100))
        offset = (safe_page - 1) * safe_per_page

        query = select(Client)
        if conditions:
            query = query.where(*conditions)
        query = query.order_by(order_expr, Client.id.desc()).offset(offset).limit(safe_per_page)

        rows = (await session.execute(query)).scalars().all()
        return list(rows), total

    @staticmethod
    async def get_client(session: AsyncSession, client_id: int) -> Client | None:
        """Get a client by ID."""
        return await session.get(Client, client_id)

    # Caller-settable columns. Identity and lifecycle columns (id, timestamps,
    # deleted_at) are deliberately absent so no caller can set them by name.
    _WRITABLE_FIELDS = frozenset(  # noqa: RUF012
        {
            "name",
            "business_name",
            "address_line1",
            "address_line2",
            "city",
            "state",
            "postal_code",
            "country",
            "email",
            "phone",
            "payment_terms_days",
            "notes",
            "tax_enabled",
            "tax_rate",
            "tax_name",
            "preferred_currency",
        }
    )

    # Nullable columns an explicit null may clear. payment_terms_days is NOT NULL,
    # so a null there means "leave unchanged" rather than an IntegrityError.
    _NULLABLE_FIELDS = _WRITABLE_FIELDS - {"payment_terms_days"}

    @staticmethod
    def _normalize_fields(fields: dict) -> dict:
        """Validate and normalize the fields that every invoice for the client inherits."""
        validate_document_fields(fields.get("payment_terms_days"), fields.get("tax_rate"))
        normalized = dict(fields)
        if "tax_rate" in normalized:
            normalized["tax_rate"] = normalize_tax_rate(normalized["tax_rate"])
        if "preferred_currency" in normalized:
            normalized["preferred_currency"] = normalize_currency_code(
                normalized["preferred_currency"]
            )
        return normalized

    @staticmethod
    async def create_client(session: AsyncSession, **kwargs) -> Client:
        """Create a new client."""
        fields = ClientService._normalize_fields(
            {k: v for k, v in kwargs.items() if k in ClientService._WRITABLE_FIELDS}
        )
        _validate_email(fields.get("email"))
        client = Client(**fields)
        session.add(client)
        await session.commit()
        await session.refresh(client)
        return client

    @staticmethod
    async def update_client(session: AsyncSession, client_id: int, **kwargs) -> Client | None:
        """Update a client in place.

        An explicitly-supplied null clears a nullable field, so an address line
        or email can be removed once set.
        """
        client = await ClientService.get_client(session, client_id)
        if not client:
            return None

        # Only a changed address: a client already holding an unusual one must stay editable.
        if kwargs.get("email") != client.email:
            _validate_email(kwargs.get("email"))
        for key, value in ClientService._normalize_fields(kwargs).items():
            if key not in ClientService._WRITABLE_FIELDS:
                continue
            if value is None and key not in ClientService._NULLABLE_FIELDS:
                continue
            setattr(client, key, value)

        client.updated_at = utc_now()
        await session.commit()
        await session.refresh(client)
        return client

    @staticmethod
    async def delete_client(session: AsyncSession, client_id: int) -> bool:
        """Soft delete a client."""
        client = await ClientService.get_client(session, client_id)
        if not client:
            return False

        client.deleted_at = utc_now()
        client.updated_at = utc_now()
        await session.commit()
        return True

    @staticmethod
    async def restore_client(session: AsyncSession, client_id: int) -> bool:
        """Restore a soft-deleted client."""
        result = await session.execute(
            select(Client).where(and_(Client.id == client_id, Client.deleted_at.is_not(None)))
        )
        client = result.scalar_one_or_none()
        if not client:
            return False

        client.deleted_at = None
        client.updated_at = utc_now()
        # The recurring sweep skipped this client while trashed; don't back-fill it.
        today = business_now(await BusinessProfile.get(session)).date()
        schedules = await session.execute(
            select(RecurringSchedule).where(RecurringSchedule.client_id == client_id)
        )
        for schedule in schedules.scalars():
            RecurringService.skip_missed_periods(schedule, today)
        await session.commit()
        return True
