"""Analytics API endpoints.

Thin HTTP layer over invoice_machine.service.analytics, which performs
currency-aware SQL aggregation. The MCP tools call the same service so the two
surfaces cannot diverge.
"""

from datetime import date

from fastapi import APIRouter, Depends, Query
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import Request

from invoice_machine.api.schemas import RecordId
from invoice_machine.database import get_session
from invoice_machine.rate_limit import limiter
from invoice_machine.service import analytics as analytics_service
from invoice_machine.service.attention import DEFAULT_ITEMS, MAX_ITEMS, needs_attention

router = APIRouter(prefix="/api/analytics", tags=["analytics"])

MAX_CLIENT_LIMIT = 100


@router.get("/dashboard")
@limiter.limit("30/minute")
async def get_dashboard_summary(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Get dashboard summary totals for invoice documents."""
    return await analytics_service.dashboard_summary(session)


@router.get("/attention")
@limiter.limit("60/minute")
async def get_needs_attention(
    request: Request,
    limit: int = Query(DEFAULT_ITEMS, ge=1, le=MAX_ITEMS, description="Max rows to return"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Invoices and quotes to act on, most pressing first, with the next step for each.

    ``total`` counts every match, including those past ``limit``.
    """
    return await needs_attention(session, limit)


@router.get("/revenue")
@limiter.limit("30/minute")
async def get_revenue_summary(
    request: Request,
    from_date: date | None = Query(
        None, description="Start date (ISO format, defaults to start of current year)"
    ),
    to_date: date | None = Query(None, description="End date (ISO format, defaults to today)"),
    group_by: str = Query(
        "month", pattern="^(month|quarter|year)$", description="How to group breakdown"
    ),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Get revenue summary for the specified period (grouped by currency).

    ``paid`` counts what has been paid on invoices issued in the period; ``received``
    counts payments dated in it.
    """
    return await analytics_service.revenue_summary(session, from_date, to_date, group_by)


@router.get("/consolidated")
@limiter.limit("30/minute")
async def get_consolidated_summary(
    request: Request,
    from_date: date | None = Query(None, description="Start date (ISO format)"),
    to_date: date | None = Query(None, description="End date (ISO format)"),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Opt-in single-currency roll-up using each invoice's captured FX rate.

    Invoices with no recorded rate, or a rate into a previous default currency, are
    excluded and counted in ``uncovered``.
    """
    return await analytics_service.consolidated_summary(
        session,
        from_date_parsed=from_date,
        to_date_parsed=to_date,
    )


@router.get("/clients")
@limiter.limit("30/minute")
async def get_client_lifetime_values(
    request: Request,
    client_id: RecordId | None = Query(None, description="Specific client ID"),
    limit: int = Query(20, ge=1, le=100, description="Max clients to return"),
    session: AsyncSession = Depends(get_session),
) -> list:
    """Get lifetime value for clients (in each client's dominant currency)."""
    return await analytics_service.client_lifetime_values(
        session, client_id=client_id, limit=min(limit, MAX_CLIENT_LIMIT)
    )
