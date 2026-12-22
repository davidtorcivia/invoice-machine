"""Invoices API endpoints."""

from datetime import date, datetime
from decimal import Decimal

from fastapi import APIRouter, Depends, HTTPException, Query, Request
from pydantic import BaseModel, ConfigDict, Field
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.api.schemas import MAX_DB_INTEGER, MAX_PAGE, LineItemCreate, RecordId
from invoice_machine.database import get_session
from invoice_machine.presenters import serialize_invoice, serialize_invoice_item
from invoice_machine.rate_limit import limiter
from invoice_machine.service.events import list_events
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.reminders import business_today
from invoice_machine.utils import (
    INVOICE_NUMBER_REGEX,
    confined_file,
    sanitize_filename_component,
)

router = APIRouter(prefix="/api/invoices", tags=["invoices"])


class InvoiceItemSchema(BaseModel):
    """Invoice item schema."""

    id: int
    description: str
    quantity: str
    unit_type: str = "qty"
    unit_price: str
    total: str
    sort_order: int

    model_config = ConfigDict(from_attributes=True)


class InvoiceSchema(BaseModel):
    """Invoice schema."""

    id: int
    invoice_number: str
    client_id: int | None = None
    client_name: str | None = None
    client_business: str | None = None
    client_address: str | None = None
    client_email: str | None = None
    status: str
    # True from the day after the due date; the stored status only catches up when the
    # daily sweep runs. Agrees with the "overdue" and "sent" list filters.
    is_overdue: bool
    paid_at: datetime | None = None
    document_type: str = "invoice"
    client_reference: str | None = None
    show_payment_instructions: bool = True
    selected_payment_methods: str | None = None  # JSON array of method IDs
    issue_date: date
    due_date: date | None = None
    payment_terms_days: int
    currency_code: str
    subtotal: str
    total: str
    tax_enabled: bool = False
    tax_rate: str = "0"
    tax_name: str = "Tax"
    tax_amount: str = "0"
    amount_paid: str = "0"
    amount_due: str = "0"
    is_partially_paid: bool = False
    # Multi-currency: rate into base_currency_code, captured at issue time
    exchange_rate: str | None = None
    base_currency_code: str | None = None
    converted_from_invoice_id: int | None = None
    converted_to_invoice_id: int | None = None
    payment_link_url: str | None = None
    payment_link_created_at: datetime | None = None
    last_reminder_sent_at: datetime | None = None
    reminders_sent: list[int] = []
    # When it was first emailed; null means never, or before this was recorded.
    first_sent_at: datetime | None = None
    quote_response: str | None = None
    quote_responded_at: datetime | None = None
    quote_responded_name: str | None = None
    notes: str | None = None
    pdf_path: str | None = None
    pdf_generated_at: datetime | None = None
    created_at: datetime
    updated_at: datetime
    deleted_at: datetime | None = None
    line_items_count: int = 0
    line_items_preview: str = ""
    items: list[InvoiceItemSchema] = []

    model_config = ConfigDict(from_attributes=True)


class InvoiceCreate(BaseModel):
    """Invoice creation schema."""

    client_id: RecordId | None = None
    issue_date: date | None = None
    due_date: date | None = None
    payment_terms_days: int | None = Field(None, ge=0, le=365)
    # Omit to use the client's preferred currency, then the business default.
    currency_code: str | None = Field(None, max_length=3)
    notes: str | None = Field(None, max_length=10000)
    document_type: str = Field("invoice", pattern="^(invoice|quote)$")
    client_reference: str | None = Field(None, max_length=100)
    show_payment_instructions: bool = True
    selected_payment_methods: str | None = Field(None, max_length=1000)
    invoice_number_override: str | None = Field(None, max_length=50, pattern=INVOICE_NUMBER_REGEX)
    # Tax settings. Default None (not 0) so an omitted value inherits the client's
    # or business profile's tax setting; 0 would force tax OFF and silently produce
    # tax-free invoices for callers (e.g. the bot API) that don't send the field.
    tax_enabled: int | None = Field(None, ge=0, le=1)
    tax_rate: Decimal | None = Field(None, ge=0, le=100)
    tax_name: str | None = Field(None, max_length=50)
    # Rate into the business base currency, captured at issue time. Omit to use
    # the profile's configured rate (or 1 when already in the base currency).
    exchange_rate: Decimal | None = Field(None, gt=0, le=Decimal("1000000"))
    items: list[LineItemCreate] | None = Field(None, max_length=100)


class InvoiceItemReplace(LineItemCreate):
    """One line of a full replacement list."""

    # An existing line to update; omit to create one.
    id: RecordId | None = None


class InvoiceUpdate(BaseModel):
    """Invoice update schema."""

    issue_date: date | None = None
    due_date: date | None = None
    payment_terms_days: int | None = Field(None, ge=0, le=365)
    status: str | None = Field(None, pattern="^(draft|sent|paid|overdue|cancelled)$")
    notes: str | None = Field(None, max_length=10000)
    document_type: str | None = Field(None, pattern="^(invoice|quote)$")
    client_reference: str | None = Field(None, max_length=100)
    show_payment_instructions: bool | None = None
    selected_payment_methods: str | None = Field(None, max_length=1000)
    tax_enabled: int | None = Field(None, ge=0, le=1)
    tax_rate: Decimal | None = Field(None, ge=0, le=100)
    tax_name: str | None = Field(None, max_length=50)
    exchange_rate: Decimal | None = Field(None, gt=0, le=Decimal("1000000"))
    # The complete list: stored lines missing from it are deleted. Omit to leave the
    # lines alone. Higher than the cap on create, because lines added one at a time
    # can take an invoice past that and it must still be editable.
    items: list[InvoiceItemReplace] | None = Field(None, max_length=1000)


class InvoiceItemUpdate(BaseModel):
    """Invoice item update schema."""

    description: str | None = Field(None, max_length=2000)
    quantity: Decimal | None = Field(None, gt=0, le=10000)
    unit_type: str | None = Field(None, pattern="^(qty|hours)$")
    # Decimal (not str) so non-numeric input is rejected at the schema with 422
    # rather than raising decimal.InvalidOperation in the service.
    unit_price: Decimal | None = Field(None, ge=0)
    sort_order: int | None = Field(None, ge=0, le=MAX_DB_INTEGER)


class BulkActionError(BaseModel):
    """Error details for a single invoice in bulk action."""

    id: int
    reason: str


class BulkActionRequest(BaseModel):
    """Bulk action request schema."""

    action: str = Field(..., pattern="^(mark_sent|mark_paid|delete)$")
    invoice_ids: list[RecordId] = Field(..., min_length=1, max_length=100)


class BulkActionResponse(BaseModel):
    """Bulk action response schema."""

    action: str
    total_requested: int
    successful: int
    failed: int
    errors: list[BulkActionError] = []


class InvoicePagination(BaseModel):
    """Pagination metadata for invoice list responses."""

    page: int
    per_page: int
    total: int
    total_pages: int
    has_next: bool
    has_prev: bool


class PaginatedInvoiceResponse(BaseModel):
    """Paginated invoice list response."""

    items: list[InvoiceSchema]
    pagination: InvoicePagination


@router.get("", response_model=list[InvoiceSchema])
@limiter.limit("120/minute")
async def list_invoices(
    request: Request,
    status: str | None = Query(None, description="Filter by status"),
    document_type: str | None = Query(
        None, pattern="^(invoice|quote)$", description="Filter by document type"
    ),
    client_id: RecordId | None = Query(None, description="Filter by client ID"),
    from_date: date | None = Query(None, description="Filter from this date"),
    to_date: date | None = Query(None, description="Filter to this date"),
    include_deleted: bool = Query(False, description="Include soft-deleted invoices"),
    sort_by: str = Query(
        "created_at",
        pattern="^(created_at|issue_date|due_date|client|invoice_number|total|status)$",
    ),
    sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
    limit: int = Query(50, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """List invoices with optional filters."""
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
        limit=limit,
    )
    today = await business_today(session)
    return [serialize_invoice(inv, today=today, include_items=False) for inv in invoices]


@router.get("/paginated", response_model=PaginatedInvoiceResponse)
@limiter.limit("120/minute")
async def list_invoices_paginated(
    request: Request,
    status: str | None = Query(None, description="Filter by status"),
    document_type: str | None = Query(
        None, pattern="^(invoice|quote)$", description="Filter by document type"
    ),
    client_id: RecordId | None = Query(None, description="Filter by client ID"),
    from_date: date | None = Query(None, description="Filter from this date"),
    to_date: date | None = Query(None, description="Filter to this date"),
    include_deleted: bool = Query(False, description="Include soft-deleted invoices"),
    sort_by: str = Query(
        "created_at",
        pattern="^(created_at|issue_date|due_date|client|invoice_number|total|status)$",
    ),
    sort_dir: str = Query("desc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1, le=MAX_PAGE),
    per_page: int = Query(25, ge=1, le=100),
    session: AsyncSession = Depends(get_session),
) -> dict:
    """List invoices with pagination metadata."""
    items, total = await InvoiceService.list_invoices_paginated(
        session,
        status=status,
        document_type=document_type,
        client_id=client_id,
        from_date=from_date,
        to_date=to_date,
        include_deleted=include_deleted,
        sort_by=sort_by,
        sort_dir=sort_dir,
        page=page,
        per_page=per_page,
    )

    total_pages = (total + per_page - 1) // per_page if total > 0 else 0
    today = await business_today(session)

    return {
        "items": [serialize_invoice(inv, today=today, include_items=False) for inv in items],
        "pagination": {
            "page": page,
            "per_page": per_page,
            "total": total,
            "total_pages": total_pages,
            "has_next": page < total_pages,
            "has_prev": page > 1,
        },
    }


@router.post("/bulk", response_model=BulkActionResponse)
@limiter.limit("30/minute")
async def bulk_action(
    request: Request,
    action_data: BulkActionRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Execute bulk action on multiple invoices."""
    result = await InvoiceService.bulk_action(
        session,
        action=action_data.action,
        invoice_ids=action_data.invoice_ids,
    )
    return result


@router.post("", response_model=InvoiceSchema, status_code=201)
@limiter.limit("60/hour")
async def create_invoice(
    request: Request,
    invoice_data: InvoiceCreate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Create new invoice."""
    items_data = None
    if invoice_data.items:
        items_data = [
            {
                "description": item.description,
                "quantity": item.quantity,
                "unit_type": item.unit_type,
                "unit_price": Decimal(str(item.unit_price)),
            }
            for item in invoice_data.items
        ]

    try:
        invoice = await InvoiceService.create_invoice(
            session,
            client_id=invoice_data.client_id,
            issue_date=invoice_data.issue_date,
            due_date=invoice_data.due_date,
            payment_terms_days=invoice_data.payment_terms_days,
            currency_code=invoice_data.currency_code,
            notes=invoice_data.notes,
            document_type=invoice_data.document_type,
            client_reference=invoice_data.client_reference,
            show_payment_instructions=invoice_data.show_payment_instructions,
            selected_payment_methods=invoice_data.selected_payment_methods,
            invoice_number_override=invoice_data.invoice_number_override,
            tax_enabled=invoice_data.tax_enabled,
            tax_rate=invoice_data.tax_rate,
            tax_name=invoice_data.tax_name,
            exchange_rate=invoice_data.exchange_rate,
            items=items_data,
        )
    except ValueError as e:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(e))

    return serialize_invoice(invoice, today=await business_today(session))


@router.get("/{invoice_id}", response_model=InvoiceSchema)
@limiter.limit("120/minute")
async def get_invoice(
    request: Request,
    invoice_id: RecordId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Get invoice by ID with items."""
    invoice = await InvoiceService.get_invoice(session, invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return serialize_invoice(invoice, today=await business_today(session))


@router.put("/{invoice_id}", response_model=InvoiceSchema)
@limiter.limit("120/minute")
async def update_invoice(
    request: Request,
    invoice_id: RecordId,
    updates: InvoiceUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Update invoice, all in one transaction, optionally replacing its line items."""
    try:
        invoice = await InvoiceService.update_invoice(
            session,
            invoice_id,
            **updates.model_dump(exclude_unset=True),
        )
    except ValueError as e:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return serialize_invoice(invoice, today=await business_today(session))


class QuoteConvertRequest(BaseModel):
    """Convert a quote into an invoice."""

    issue_date: date | None = None
    payment_terms_days: int | None = Field(default=None, ge=0, le=365)
    invoice_number_override: str | None = Field(
        default=None, max_length=50, pattern=INVOICE_NUMBER_REGEX
    )


@router.post("/{invoice_id}/convert", response_model=InvoiceSchema, status_code=201)
@limiter.limit("60/hour")
async def convert_quote(
    request: Request,
    invoice_id: RecordId,
    data: QuoteConvertRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Create an invoice from an accepted quote, keeping the quote intact."""
    payload = data or QuoteConvertRequest()
    try:
        invoice = await InvoiceService.convert_quote_to_invoice(
            session,
            invoice_id,
            issue_date=payload.issue_date,
            payment_terms_days=payload.payment_terms_days,
            invoice_number_override=payload.invoice_number_override,
        )
    except ValueError as e:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(e))

    if invoice is None:
        raise HTTPException(status_code=404, detail="Quote not found")
    return serialize_invoice(invoice, today=await business_today(session))


class DuplicateRequest(BaseModel):
    """Copy an invoice or quote into a new draft."""

    issue_date: date | None = None


@router.post("/{invoice_id}/duplicate", response_model=InvoiceSchema, status_code=201)
@limiter.limit("60/hour")
async def duplicate_invoice(
    request: Request,
    invoice_id: RecordId,
    data: DuplicateRequest | None = None,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Create a draft with the same client, lines, tax, terms and notes."""
    try:
        invoice = await InvoiceService.duplicate_invoice(
            session, invoice_id, issue_date=data.issue_date if data else None
        )
    except ValueError as e:
        await session.rollback()
        raise HTTPException(status_code=400, detail=str(e))
    if invoice is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return serialize_invoice(invoice, today=await business_today(session))


class InvoiceEventSchema(BaseModel):
    """One entry of an invoice's activity history."""

    id: int
    type: str
    detail: dict
    created_at: datetime


@router.get("/{invoice_id}/events", response_model=list[InvoiceEventSchema])
@limiter.limit("120/minute")
async def list_invoice_events(
    request: Request,
    invoice_id: RecordId,
    session: AsyncSession = Depends(get_session),
) -> list[dict]:
    """What has happened to an invoice, newest first."""
    if not await InvoiceService.get_invoice(session, invoice_id):
        raise HTTPException(status_code=404, detail="Invoice not found")
    return await list_events(session, invoice_id)


@router.delete("/{invoice_id}", status_code=204)
@limiter.limit("60/minute")
async def delete_invoice(
    request: Request,
    invoice_id: RecordId,
    session: AsyncSession = Depends(get_session),
):
    """Delete invoice (soft delete)."""
    success = await InvoiceService.delete_invoice(session, invoice_id)
    if not success:
        raise HTTPException(status_code=404, detail="Invoice not found")


@router.post("/{invoice_id}/restore", response_model=InvoiceSchema)
@limiter.limit("60/minute")
async def restore_invoice(
    request: Request,
    invoice_id: RecordId,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Restore deleted invoice."""
    success = await InvoiceService.restore_invoice(session, invoice_id)
    if not success:
        raise HTTPException(status_code=404, detail="Invoice not found or not deleted")

    invoice = await InvoiceService.get_invoice(session, invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return serialize_invoice(invoice, today=await business_today(session))


@router.post("/{invoice_id}/items", response_model=InvoiceItemSchema, status_code=201)
@limiter.limit("120/minute")
async def add_invoice_item(
    request: Request,
    invoice_id: RecordId,
    item: LineItemCreate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Add line item to invoice."""
    try:
        created = await InvoiceService.add_item(
            session,
            invoice_id,
            item.description,
            item.quantity,
            item.unit_price,
            item.sort_order,
            item.unit_type,
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if created is None:
        raise HTTPException(status_code=404, detail="Invoice not found")
    return {
        **serialize_invoice_item(created),
    }


@router.put("/{invoice_id}/items/{item_id}", response_model=InvoiceItemSchema)
@limiter.limit("120/minute")
async def update_invoice_item(
    request: Request,
    invoice_id: RecordId,
    item_id: RecordId,
    updates: InvoiceItemUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Update line item."""
    try:
        item = await InvoiceService.update_item(
            session, item_id, invoice_id=invoice_id, **updates.model_dump(exclude_unset=True)
        )
    except ValueError as e:
        raise HTTPException(status_code=400, detail=str(e))
    if not item:
        raise HTTPException(status_code=404, detail="Item not found")
    return {
        **serialize_invoice_item(item),
    }


@router.delete("/{invoice_id}/items/{item_id}", status_code=204)
@limiter.limit("120/minute")
async def delete_invoice_item(
    request: Request,
    invoice_id: RecordId,
    item_id: RecordId,
    session: AsyncSession = Depends(get_session),
):
    """Remove line item."""
    success = await InvoiceService.remove_item(session, item_id, invoice_id=invoice_id)
    if not success:
        raise HTTPException(status_code=404, detail="Item not found")


@router.post("/{invoice_id}/generate-pdf")
@limiter.limit("30/hour")
async def generate_invoice_pdf(
    request: Request,
    invoice_id: RecordId,
    session: AsyncSession = Depends(get_session),
):
    """Generate PDF for invoice."""
    from invoice_machine.config import get_settings
    from invoice_machine.pdf.generator import store_invoice_pdf

    settings = get_settings()
    invoice = await InvoiceService.get_invoice(session, invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    await store_invoice_pdf(session, invoice, force=True)

    return {
        "invoice_id": invoice.id,
        "invoice_number": invoice.invoice_number,
        "pdf_url": f"{settings.app_base_url}/api/invoices/{invoice.id}/pdf",
        "generated_at": invoice.pdf_generated_at.isoformat() if invoice.pdf_generated_at else None,
    }


@router.get("/{invoice_id}/pdf")
@limiter.limit("60/minute")
async def get_invoice_pdf(
    request: Request,
    invoice_id: RecordId,
    session: AsyncSession = Depends(get_session),
):
    """Get generated PDF for invoice, generating if needed."""
    from fastapi.responses import FileResponse

    from invoice_machine.config import get_settings
    from invoice_machine.pdf.generator import store_invoice_pdf

    settings = get_settings()
    invoice = await InvoiceService.get_invoice(session, invoice_id)
    if not invoice:
        raise HTTPException(status_code=404, detail="Invoice not found")

    # Renders only when missing or stale; a fresh PDF is served straight off disk.
    await store_invoice_pdf(session, invoice)

    # pdf_path is stored as "pdfs/{name}.pdf" and regenerated server-side,
    # but treat it as untrusted: only the basename, confined to pdf_dir.
    if not invoice.pdf_path:
        raise HTTPException(status_code=400, detail="Invalid PDF path")

    import os

    safe_filename = os.path.basename(invoice.pdf_path)
    if not safe_filename or not all(c.isalnum() or c in "._-" for c in safe_filename):
        raise HTTPException(status_code=400, detail="Invalid PDF path")

    pdf_path = confined_file(settings.pdf_dir, safe_filename)
    if pdf_path is None or not pdf_path.is_file():
        raise HTTPException(status_code=404, detail="PDF file not found")

    client_part = ""
    if invoice.client_business:
        safe_client = "".join(c for c in invoice.client_business if c.isalnum() or c in " -_")
        safe_client = safe_client.strip()
        if safe_client:
            client_part = f"{safe_client} - "

    safe_invoice_number = sanitize_filename_component(
        invoice.invoice_number, f"invoice-{invoice.id}"
    )
    filename = f"{client_part}{safe_invoice_number}.pdf"

    return FileResponse(
        pdf_path,
        media_type="application/pdf",
        filename=filename,
        # Without it a browser guesses a lifetime from the file's age and can hand
        # back the document from before a correction.
        headers={"Cache-Control": "no-store"},
    )
