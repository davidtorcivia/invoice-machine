"""Client MCP tools."""

from __future__ import annotations

from typing import cast

from mcp.server.mcpserver.exceptions import ToolError

from invoice_machine.presenters import serialize_client
from invoice_machine.service.clients import ClientService
from invoice_machine.service.common import normalize_currency_code

from .annotations import ADDITIVE, ADDITIVE_IDEMPOTENT, DESTRUCTIVE, READ_ONLY, UPDATE
from .context import get_session, mcp
from .schemas import ClientOut


@mcp.tool(annotations=READ_ONLY)
async def list_clients(
    search: str | None = None,
    include_deleted: bool = False,
) -> list[ClientOut]:
    """List all clients, optionally filtering by name or business name."""
    async with get_session() as session:
        clients = await ClientService.list_clients(
            session, search=search, include_deleted=include_deleted
        )
        return cast(
            list[ClientOut], [serialize_client(client, json_ready=True) for client in clients]
        )


@mcp.tool(annotations=READ_ONLY)
async def get_client(client_id: int) -> ClientOut:
    """Get client by ID."""
    async with get_session() as session:
        client = await ClientService.get_client(session, client_id)
        if not client:
            raise ToolError(f"Client {client_id} not found")
        return cast(ClientOut, serialize_client(client, json_ready=True))


@mcp.tool(annotations=ADDITIVE)
async def create_client(
    name: str | None = None,
    business_name: str | None = None,
    address_line1: str | None = None,
    address_line2: str | None = None,
    city: str | None = None,
    state: str | None = None,
    postal_code: str | None = None,
    country: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    payment_terms_days: int = 30,
    notes: str | None = None,
    preferred_currency: str | None = None,
    tax_enabled: int | None = None,
    tax_rate: float | None = None,
    tax_name: str | None = None,
) -> ClientOut:
    """
    Create a new client.

    At minimum, provide either name or business_name to identify the client.

    Args:
        preferred_currency: 3-letter code new invoices for this client default to
            (default: the business currency)
        tax_enabled: Per-client tax override (None = use global, 0 = disabled, 1 = enabled)
        tax_rate: Per-client tax rate override (e.g. 8.25 for 8.25%)
        tax_name: Per-client tax name override (e.g. "Sales Tax")
    """
    async with get_session() as session:
        kwargs = {
            "name": name,
            "business_name": business_name,
            "address_line1": address_line1,
            "address_line2": address_line2,
            "city": city,
            "state": state,
            "postal_code": postal_code,
            "country": country,
            "email": email,
            "phone": phone,
            "payment_terms_days": payment_terms_days,
            "notes": notes,
            "preferred_currency": normalize_currency_code(preferred_currency),
            "tax_enabled": tax_enabled,
            "tax_name": tax_name,
        }
        if tax_rate is not None:
            from decimal import Decimal

            kwargs["tax_rate"] = Decimal(str(tax_rate))

        client = await ClientService.create_client(session, **kwargs)

        return cast(ClientOut, serialize_client(client, json_ready=True))


@mcp.tool(annotations=UPDATE)
async def update_client(
    client_id: int,
    name: str | None = None,
    business_name: str | None = None,
    address_line1: str | None = None,
    address_line2: str | None = None,
    city: str | None = None,
    state: str | None = None,
    postal_code: str | None = None,
    country: str | None = None,
    email: str | None = None,
    phone: str | None = None,
    payment_terms_days: int | None = None,
    notes: str | None = None,
    preferred_currency: str | None = None,
    tax_enabled: int | None = None,
    tax_rate: float | None = None,
    tax_name: str | None = None,
) -> ClientOut:
    """
    Update client fields. Only provide the fields you want to change.

    Args:
        preferred_currency: 3-letter code new invoices for this client default to
            (default: the business currency; an empty string clears it)
        tax_enabled: Per-client tax override (None = use global, 0 = disabled, 1 = enabled)
        tax_rate: Per-client tax rate override (e.g. 8.25 for 8.25%)
        tax_name: Per-client tax name override (e.g. "Sales Tax")
    """
    async with get_session() as session:
        updates = {}
        local_vars = {
            "name": name,
            "business_name": business_name,
            "address_line1": address_line1,
            "address_line2": address_line2,
            "city": city,
            "state": state,
            "postal_code": postal_code,
            "country": country,
            "email": email,
            "phone": phone,
            "payment_terms_days": payment_terms_days,
            "notes": notes,
            "tax_enabled": tax_enabled,
            "tax_name": tax_name,
        }
        for k, v in local_vars.items():
            if v is not None:
                updates[k] = v

        if preferred_currency is not None:
            updates["preferred_currency"] = normalize_currency_code(preferred_currency)
        if tax_rate is not None:
            from decimal import Decimal

            updates["tax_rate"] = Decimal(str(tax_rate))

        client = await ClientService.update_client(session, client_id, **updates)

        if not client:
            raise ToolError(f"Client {client_id} not found")
        return cast(ClientOut, serialize_client(client, json_ready=True))


@mcp.tool(annotations=DESTRUCTIVE)
async def delete_client(client_id: int) -> bool:
    """Move client to trash (soft delete)."""
    async with get_session() as session:
        return await ClientService.delete_client(session, client_id)


@mcp.tool(annotations=ADDITIVE_IDEMPOTENT)
async def restore_client(client_id: int) -> bool:
    """Restore a client from trash."""
    async with get_session() as session:
        return await ClientService.restore_client(session, client_id)
