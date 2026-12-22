"""Lines billed before, offered again so a rate is not retyped from memory."""

from sqlalchemy import case, func, literal, select
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import BusinessProfile, Client, Invoice, InvoiceItem
from invoice_machine.service.common import resolve_currency
from invoice_machine.service.search import like_pattern

MAX_PAST_LINES = 50


async def past_line_items(
    session: AsyncSession,
    *,
    query: str = "",
    client_id: int | None = None,
    currency_code: str | None = None,
    limit: int = 8,
) -> list[dict]:
    """Distinct past lines matching every word of ``query``, this client's first.

    Each description and unit type appears once, at the price this client last paid
    for it, or the latest price anyone paid when this client never did: listing older
    prices would bring back a rate that has since been raised. Only one currency is
    searched (the given one, else the client's, else the default), because the same
    number in another currency is a different price.
    """
    client = await session.get(Client, client_id) if client_id is not None else None
    if client_id is not None and client is None:
        raise ValueError(f"Client {client_id} not found")
    currency = resolve_currency(currency_code, client, await BusinessProfile.get(session))

    mine = case((Invoice.client_id == client_id, 1), else_=0) if client else literal(0)
    times_used = func.count()
    # SQLite takes a group's plain columns from the row that holds its one max(), so
    # this picks the price of the client's own latest line. Ranking with a window
    # function instead takes three times as long on 60,000 lines.
    latest = func.max(func.printf("%d%s%012d", mine, Invoice.issue_date, InvoiceItem.id))
    rows = await session.execute(
        select(
            func.trim(InvoiceItem.description).label("description"),
            InvoiceItem.unit_type,
            InvoiceItem.unit_price,
            Invoice.issue_date,
            func.coalesce(func.nullif(Invoice.client_business, ""), Invoice.client_name).label(
                "client_name"
            ),
            mine.label("mine"),
            times_used.label("times_used"),
            latest,
        )
        .join(Invoice, Invoice.id == InvoiceItem.invoice_id)
        .where(
            Invoice.deleted_at.is_(None),
            Invoice.currency_code == currency,
            func.trim(InvoiceItem.description) != "",
            *(
                InvoiceItem.description.ilike(like_pattern(word), escape="\\")
                for word in query.split()
            ),
        )
        .group_by(func.lower(func.trim(InvoiceItem.description)), InvoiceItem.unit_type)
        .order_by(mine.desc(), Invoice.issue_date.desc(), times_used.desc(), InvoiceItem.id.desc())
        .limit(max(1, min(limit, MAX_PAST_LINES)))
    )
    return [
        {
            "description": row.description,
            "unit_type": row.unit_type,
            "unit_price": str(row.unit_price),
            "currency_code": currency,
            "last_used": row.issue_date.isoformat(),
            "times_used": row.times_used,
            "client_name": row.client_name,
            "same_client": bool(row.mine),
        }
        for row in rows
    ]
