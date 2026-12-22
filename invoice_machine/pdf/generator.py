"""PDF generator using WeasyPrint."""

import base64
import os
import tempfile
from collections.abc import Sequence
from datetime import date
from decimal import Decimal
from pathlib import Path
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from jinja2 import Environment, FileSystemLoader, select_autoescape
from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool
from weasyprint import HTML
from weasyprint.urls import URLFetcher

from invoice_machine.config import get_settings
from invoice_machine.database import BusinessProfile, Invoice, InvoiceItem
from invoice_machine.service.common import (
    format_currency,
    format_quantity,
    takes_online_payment,
)
from invoice_machine.utils import (
    confined_file,
    detect_image_type,
    ensure_utc,
    sanitize_filename_component,
    utc_now,
)

settings = get_settings()

template_dir = Path(__file__).parent
env = Environment(
    loader=FileSystemLoader(template_dir),
    autoescape=select_autoescape(["html"]),
)


def strftime_filter(date_obj, format_str="%m/%d/%y"):
    """Format a date object as a string."""
    if date_obj is None:
        return ""
    if hasattr(date_obj, "strftime"):
        return date_obj.strftime(format_str)
    return str(date_obj)


def zfill_filter(value, width):
    """Pad a value with zeros to the specified width."""
    return str(value).zfill(width)


env.filters["strftime"] = strftime_filter
env.filters["zfill"] = zfill_filter
env.filters["format_quantity"] = format_quantity


def invoice_pdf_filename(invoice: Invoice) -> str:
    """Build the on-disk PDF filename for an invoice.

    The invoice id is part of the name because ``sanitize_filename_component``
    drops dots and other punctuation: "INV.001" and "INV001" are distinct,
    unique invoice numbers that both sanitize to "INV001", so a number-only
    filename let one invoice's PDF be served (and emailed) for another.
    The user-facing download name is built separately from the raw number.
    """
    safe_invoice_number = sanitize_filename_component(
        invoice.invoice_number, f"invoice-{invoice.id}"
    )
    return f"{safe_invoice_number}-{invoice.id}.pdf"


def _generate_pdf_sync(html: str, pdf_path: Path) -> None:
    """Render the PDF synchronously; call it off the event loop.

    The render goes to a temp file in the same directory and is then moved into
    place with os.replace, so a concurrent reader (or a render that fails
    halfway) can never observe a truncated PDF at the destination path.
    """
    pdf_path.parent.mkdir(parents=True, exist_ok=True)
    fd, tmp_name = tempfile.mkstemp(suffix=".pdf.tmp", dir=pdf_path.parent)
    os.close(fd)
    tmp_path = Path(tmp_name)
    try:
        # Only inline data: URIs (the logo). Refusing file: and http: stops CSS or
        # HTML injection from reading local files or reaching internal hosts.
        fetcher = URLFetcher(allowed_protocols={"data"})
        HTML(string=html, url_fetcher=fetcher).write_pdf(tmp_path)
        os.replace(tmp_path, pdf_path)
    finally:
        tmp_path.unlink(missing_ok=True)


def _read_logo_bytes(business: BusinessProfile) -> bytes | None:
    """Read the configured logo, refusing anything outside the logo directory."""
    if not business.logo_path:
        return None

    logo_file = confined_file(settings.logo_dir, business.logo_path)
    if logo_file is None or not logo_file.is_file():
        return None

    return logo_file.read_bytes()


def get_logo_data_uri(business: BusinessProfile) -> str | None:
    """Get the logo as a complete ``data:`` URI with a content-derived MIME type."""
    data = _read_logo_bytes(business)
    if data is None:
        return None
    # MIME from the bytes: the stored filename extension is attacker-influenced.
    detected = detect_image_type(data)
    mime = detected[1] if detected else "application/octet-stream"
    encoded = base64.b64encode(data).decode("ascii")
    return f"data:{mime};base64,{encoded}"


def _payment_instructions(invoice: Invoice, business: BusinessProfile) -> tuple[str | None, bool]:
    """Resolve the invoice's payment instructions and whether to print them.

    The chosen payment methods win; the business default fills in only when the
    invoice asks for instructions and no chosen method supplied any.
    """
    show_payment_instructions = bool(getattr(invoice, "show_payment_instructions", True))
    payment_instructions = None
    selected_payment_methods = getattr(invoice, "selected_payment_methods_list", [])

    if selected_payment_methods:
        available_methods = getattr(business, "payment_methods_list", [])

        if available_methods:
            selected_methods_list = []
            for method in available_methods:
                if method.get("id") in selected_payment_methods:
                    selected_methods_list.append(method)

            if selected_methods_list:
                if len(selected_methods_list) == 1:
                    method = selected_methods_list[0]
                    payment_instructions = method.get("instructions", "")
                else:
                    instructions_parts = []
                    for method in selected_methods_list:
                        name = method.get("name", "")
                        instructions = method.get("instructions", "")
                        if name and instructions:
                            instructions_parts.append(f"{name}:\n{instructions}")
                        elif instructions:
                            instructions_parts.append(instructions)
                    payment_instructions = "\n\n".join(instructions_parts)

    if show_payment_instructions and not payment_instructions:
        payment_instructions = getattr(business, "default_payment_instructions", None)

    show_payment_section = bool(
        payment_instructions and (selected_payment_methods or show_payment_instructions)
    )
    return payment_instructions, show_payment_section


def _paid_date(invoice: Invoice, business: BusinessProfile) -> date | None:
    """The day the invoice was settled, on the business's calendar rather than UTC's."""
    paid_at = ensure_utc(invoice.paid_at)
    if paid_at is None:
        return None
    try:
        return paid_at.astimezone(ZoneInfo(business.business_timezone or "UTC")).date()
    except (ZoneInfoNotFoundError, ValueError):
        return paid_at.date()


def document_context(
    business: BusinessProfile,
    invoice: Invoice,
    items: Sequence[InvoiceItem],
    logo_data_uri: str | None = None,
) -> dict:
    """What a document shows its client. The PDF and the client page both render this."""
    is_quote = invoice.document_type == "quote"
    is_cancelled = invoice.status == "cancelled"
    amount_paid = invoice.amount_paid or Decimal("0.00")
    amount_due = invoice.amount_due
    # Only a bill with something still owed may invite payment: a quote is not a
    # bill, and a client who pays a cancelled or settled one has to be refunded.
    is_payable = not is_quote and not is_cancelled and amount_due > 0

    payment_instructions, show_payment_section = _payment_instructions(invoice, business)
    unit_types = {item.unit_type for item in items}

    return dict(
        business=business,
        invoice=invoice,
        items=items,
        logo_data_uri=logo_data_uri,
        format_money=format_currency,
        all_hours=unit_types == {"hours"},
        mixed_units=len(unit_types) > 1,
        is_quote=is_quote,
        is_cancelled=is_cancelled,
        is_settled=not is_quote
        and amount_due <= 0
        and (amount_paid > 0 or invoice.status == "paid"),
        # "" means the owner removed them from this document; only None takes the default.
        notes=invoice.notes if invoice.notes is not None else business.default_notes,
        paid_date=_paid_date(invoice, business) if invoice.status == "paid" else None,
        payment_instructions=(
            payment_instructions if is_payable and show_payment_section else None
        ),
        document_link_url=invoice.payment_link_url,
        pays_online=takes_online_payment(business, invoice),
        amount_paid=amount_paid,
        amount_due=amount_due,
    )


def render_invoice_html(
    business: BusinessProfile,
    invoice: Invoice,
    items: Sequence[InvoiceItem],
    logo_data_uri: str | None = None,
) -> str:
    """Fill the document template. Needs no database, so a render can be checked alone.

    Drafts carry no marker: the email flow renders the PDF while the invoice is still a
    draft, so a badge would go out on every first send.
    """
    return env.get_template("template.html").render(
        **document_context(business, invoice, items, logo_data_uri)
    )


async def generate_pdf(session: AsyncSession, invoice: Invoice) -> str:
    """Render the invoice PDF and return its path relative to the data directory."""
    business = await BusinessProfile.get_or_create(session)

    result = await session.execute(
        select(InvoiceItem)
        .where(InvoiceItem.invoice_id == invoice.id)
        .order_by(InvoiceItem.sort_order)
    )
    items = result.scalars().all()

    logo_data_uri = await run_in_threadpool(get_logo_data_uri, business)
    html = render_invoice_html(business, invoice, items, logo_data_uri)

    pdf_filename = invoice_pdf_filename(invoice)
    pdf_path = settings.pdf_dir / pdf_filename

    await run_in_threadpool(_generate_pdf_sync, html, pdf_path)

    return f"pdfs/{pdf_filename}"


def _stored_pdf_exists(pdf_path: str) -> bool:
    """Backups exclude pdfs/, so a fresh stamp can point at a file that is gone."""
    candidate = confined_file(settings.pdf_dir, Path(pdf_path).name)
    return candidate is not None and candidate.is_file()


async def store_invoice_pdf(session: AsyncSession, invoice: Invoice, *, force: bool = False) -> str:
    """Render the invoice PDF when it is missing or stale and persist the stamp.

    Every caller (REST, MCP, the email flow) must go through this so the
    freshness bookkeeping stays consistent.

    ``updated_at`` is pinned to its stored value via an explicit Core UPDATE.
    The column's ``onupdate`` default would otherwise stamp it at flush time —
    always a hair *later* than the ``pdf_generated_at`` written in the same
    statement — leaving the invoice permanently "stale" and re-rendering the PDF
    on every single fetch.
    """
    # The document also prints the profile: a client must never be sent the old
    # bank details because only the invoice was checked. Loaded before the stamp
    # is taken, since creating a missing profile gives it a fresh updated_at.
    business = await BusinessProfile.get_or_create(session)
    profile_updated_at = ensure_utc(business.updated_at)
    rendered_at = ensure_utc(invoice.pdf_generated_at)
    if (
        not force
        and invoice.pdf_path
        and not invoice.needs_pdf_regeneration
        and not (profile_updated_at and rendered_at and profile_updated_at > rendered_at)
        and _stored_pdf_exists(invoice.pdf_path)
    ):
        return invoice.pdf_path

    # Before the render, so an edit made while it runs still counts as newer.
    generated_at = utc_now()
    pdf_path = await generate_pdf(session, invoice)
    await session.execute(
        update(Invoice)
        .where(Invoice.id == invoice.id)
        .values(
            pdf_path=pdf_path,
            pdf_generated_at=generated_at,
            # The column, not the loaded value: an edit committed during the
            # render has moved it, and must leave this PDF stale.
            updated_at=Invoice.updated_at,
        )
    )
    await session.commit()

    invoice.pdf_path = pdf_path
    invoice.pdf_generated_at = generated_at
    return pdf_path
