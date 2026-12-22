"""Clients API endpoints."""

from datetime import datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field, field_validator
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.api.schemas import MAX_PAGE, RecordId
from invoice_machine.database import Client, get_session
from invoice_machine.rate_limit import limiter
from invoice_machine.service.clients import ClientService

router = APIRouter(prefix="/api/clients", tags=["clients"])


class ClientSchema(BaseModel):
    """Client schema."""

    id: int
    name: str | None = None
    business_name: str | None = None
    address_line1: str | None = None
    address_line2: str | None = None
    city: str | None = None
    state: str | None = None
    postal_code: str | None = None
    country: str | None = None
    email: str | None = None
    phone: str | None = None
    payment_terms_days: int = 30
    notes: str | None = None
    # Tax settings (null = use global default)
    tax_enabled: int | None = None
    tax_rate: str | None = None
    tax_name: str | None = None
    # Currency preference (null = use global default)
    preferred_currency: str | None = None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None

    model_config = ConfigDict(from_attributes=True)

    @field_validator("tax_rate", mode="before")
    @classmethod
    def convert_tax_rate(cls, v):
        """The column is a Decimal; without this one client with a rate fails every list."""
        return None if v is None else str(v)


class ClientCreate(BaseModel):
    """Client creation schema."""

    name: str | None = Field(None, max_length=255)
    business_name: str | None = Field(None, max_length=255)
    address_line1: str | None = Field(None, max_length=500)
    address_line2: str | None = Field(None, max_length=500)
    city: str | None = Field(None, max_length=100)
    state: str | None = Field(None, max_length=100)
    postal_code: str | None = Field(None, max_length=20)
    country: str | None = Field(None, max_length=100)
    email: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=50)
    payment_terms_days: int = Field(30, ge=0, le=365)
    notes: str | None = Field(None, max_length=10000)
    # Tax settings (null = use global default)
    tax_enabled: int | None = Field(None, ge=0, le=1)
    tax_rate: Decimal | None = Field(None, ge=0, le=100)
    tax_name: str | None = Field(None, max_length=50)
    # Currency preference (null = use global default)
    preferred_currency: str | None = Field(None, max_length=3)


class ClientUpdate(BaseModel):
    """Client update schema."""

    name: str | None = Field(None, max_length=255)
    business_name: str | None = Field(None, max_length=255)
    address_line1: str | None = Field(None, max_length=500)
    address_line2: str | None = Field(None, max_length=500)
    city: str | None = Field(None, max_length=100)
    state: str | None = Field(None, max_length=100)
    postal_code: str | None = Field(None, max_length=20)
    country: str | None = Field(None, max_length=100)
    email: str | None = Field(None, max_length=255)
    phone: str | None = Field(None, max_length=50)
    payment_terms_days: int | None = Field(None, ge=0, le=365)
    notes: str | None = Field(None, max_length=10000)
    # Tax settings (null = use global default)
    tax_enabled: int | None = Field(None, ge=0, le=1)
    tax_rate: Decimal | None = Field(None, ge=0, le=100)
    tax_name: str | None = Field(None, max_length=50)
    # Currency preference (null = use global default)
    preferred_currency: str | None = Field(None, max_length=3)


class PaginatedClients(BaseModel):
    """Paginated client list response."""

    clients: list[ClientSchema]
    page: int
    per_page: int
    total: int
    total_pages: int
    has_next: bool
    has_prev: bool


@router.get("", response_model=list[ClientSchema])
@limiter.limit("120/minute")
async def list_clients(
    request: Request,
    search: str | None = Query(None, description="Search by name or business name"),
    include_deleted: bool = Query(False, description="Include soft-deleted clients"),
    session: AsyncSession = Depends(get_session),
) -> list[Client]:
    """List all clients (unpaginated; used for selectors/dropdowns)."""
    return await ClientService.list_clients(session, search=search, include_deleted=include_deleted)


# NOTE: must be declared before "/{client_id}" so it isn't matched as an id.
@router.get("/paginated", response_model=PaginatedClients)
@limiter.limit("120/minute")
async def list_clients_paginated(
    request: Request,
    search: str | None = Query(None, description="Search by name or business name"),
    include_deleted: bool = Query(False, description="Include soft-deleted clients"),
    sort_by: str = Query("created_at"),
    sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1, le=MAX_PAGE),
    per_page: int = Query(24, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """List clients with server-side search, sorting, and pagination."""
    clients, total = await ClientService.list_clients_paginated(
        session,
        search=search,
        include_deleted=include_deleted,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        per_page=per_page,
    )
    total_pages = (total + per_page - 1) // per_page if total else 0
    return {
        "clients": clients,
        "page": page,
        "per_page": per_page,
        "total": total,
        "total_pages": total_pages,
        "has_next": page < total_pages,
        "has_prev": page > 1,
    }


@router.post("", response_model=ClientSchema, status_code=201)
@limiter.limit("30/hour")
async def create_client(
    request: Request,
    client_data: ClientCreate,
    session: AsyncSession = Depends(get_session),
) -> Client:
    """Create new client."""
    try:
        return await ClientService.create_client(session, **client_data.model_dump())
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None


@router.get("/{client_id}", response_model=ClientSchema)
@limiter.limit("120/minute")
async def get_client(
    request: Request,
    client_id: RecordId,
    session: AsyncSession = Depends(get_session),
) -> Client:
    """Get client by ID."""
    client = await ClientService.get_client(session, client_id)
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return client


@router.put("/{client_id}", response_model=ClientSchema)
@limiter.limit("60/hour")
async def update_client(
    request: Request,
    client_id: RecordId,
    updates: ClientUpdate,
    session: AsyncSession = Depends(get_session),
) -> Client:
    """Update client."""
    try:
        client = await ClientService.update_client(
            session, client_id, **updates.model_dump(exclude_unset=True)
        )
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None
    if not client:
        raise HTTPException(status_code=404, detail="Client not found")
    return client


@router.delete("/{client_id}", status_code=204)
@limiter.limit("30/hour")
async def delete_client(
    request: Request,
    client_id: RecordId,
    session: AsyncSession = Depends(get_session),
):
    """Delete client (soft delete)."""
    success = await ClientService.delete_client(session, client_id)
    if not success:
        raise HTTPException(status_code=404, detail="Client not found")


@router.post("/{client_id}/restore", response_model=ClientSchema)
@limiter.limit("30/hour")
async def restore_client(
    request: Request,
    client_id: RecordId,
    session: AsyncSession = Depends(get_session),
) -> Client:
    """Restore deleted client."""
    success = await ClientService.restore_client(session, client_id)
    if not success:
        raise HTTPException(status_code=404, detail="Client not found or not deleted")

    client = await ClientService.get_client(session, client_id)
    if client is None:
        raise HTTPException(status_code=404, detail="Client not found")
    return client
