"""Who gets a client link, what it is called, and when a quote's answer is withdrawn."""

import asyncio
from decimal import Decimal

import pytest
from mcp.server.mcpserver.exceptions import ToolError
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker, create_async_engine

import invoice_machine.database as db
from invoice_machine.database import Base, BusinessProfile, Invoice
from invoice_machine.email import expand_template
from invoice_machine.mcp import client_link_tools, invoice_tools, profile_tools
from invoice_machine.pdf.generator import render_invoice_html
from invoice_machine.service.events import list_events
from invoice_machine.service.invoices import InvoiceService
from invoice_machine.service.quote_responses import ACCEPTED, quote_terms, record_response
from invoice_machine.service.stripe_links import ensure_payment_link

BASE = "https://inv.example"
LINE = {"description": "Work", "quantity": 1, "unit_price": "100.00"}


async def _quote(session, **fields):
    quote = await InvoiceService.create_invoice(
        session, document_type="quote", items=[LINE, {**LINE, "description": "More"}], **fields
    )
    return await InvoiceService.update_invoice(session, quote.id, status="sent")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("document_type", "links", "payments", "expected"),
    [
        ("quote", 0, 1, None),
        ("quote", 1, 0, "View and respond online"),
        ("invoice", 0, 0, None),
        ("invoice", 1, 0, "View online"),
        ("invoice", 0, 1, "View and pay online"),
    ],
)
async def test_which_documents_get_a_link_and_what_it_promises(
    db_session, business_profile, document_type, links, payments, expected
):
    business_profile.app_base_url = BASE
    business_profile.client_links_enabled = links
    business_profile.payments_enabled = payments
    document = await InvoiceService.create_invoice(
        db_session, document_type=document_type, items=[LINE]
    )

    url = await ensure_payment_link(db_session, business_profile, document)

    summary = expand_template("{payment_summary}", document, business_profile)
    placeholders = expand_template("{document_link}|{payment_link}", document, business_profile)
    html = render_invoice_html(business_profile, document, document.items)
    if expected is None:
        assert url is None
        assert "online" not in summary
        assert placeholders == "|"
        return
    assert f"\n{expected}: {url}" in summary
    can_pay = "pay" in expected
    assert placeholders == f"{url}|{url if can_pay else ''}"
    assert f"{'Pay' if can_pay else 'View'} this {document_type} online" in html


@pytest.mark.asyncio
async def test_no_link_is_emailed_that_clients_cannot_open(db_session, business_profile):
    business_profile.app_base_url = "http://localhost:8080"
    business_profile.client_links_enabled = 1
    quote = await _quote(db_session)
    assert await ensure_payment_link(db_session, business_profile, quote) is None


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("edit", "kept"),
    [
        ({"notes": "New note", "client_reference": "PO-1"}, True),
        # The edit form sends every line back, whether or not one changed.
        ({"items": [{**LINE, "description": "More"}, LINE]}, True),
        ({"items": [LINE, {**LINE, "description": "Less"}]}, False),
        ({"tax_enabled": 1, "tax_rate": Decimal("10")}, False),
    ],
)
async def test_editing_the_terms_withdraws_the_answer(db_session, business_profile, edit, kept):
    quote = await _quote(db_session)
    terms = await quote_terms(db_session, quote)
    assert await record_response(db_session, quote, ACCEPTED, terms, name="Dana") == "recorded"

    updated = await InvoiceService.update_invoice(db_session, quote.id, **edit)

    assert updated.quote_response == (ACCEPTED if kept else None)
    assert updated.quote_responded_name == ("Dana" if kept else None)
    latest = (await list_events(db_session, quote.id))[0]
    if not kept:
        assert latest["type"] == "quote_response_cleared"


@pytest.mark.asyncio
@pytest.mark.parametrize("change", ["add", "update", "remove"])
async def test_changing_one_line_withdraws_the_answer(db_session, business_profile, change):
    quote = await _quote(db_session)
    item_id = quote.items[0].id
    terms = await quote_terms(db_session, quote)
    await record_response(db_session, quote, ACCEPTED, terms, name="Dana")

    if change == "add":
        await InvoiceService.add_item(
            db_session, quote.id, description="Extra", quantity=1, unit_price=Decimal("5")
        )
    elif change == "update":
        await InvoiceService.update_item(db_session, item_id, unit_price=Decimal("5"))
    else:
        await InvoiceService.remove_item(db_session, item_id)

    await db_session.refresh(quote)
    assert quote.quote_response is None


@pytest.mark.asyncio
async def test_only_one_of_many_simultaneous_answers_counts(tmp_path):
    engine = create_async_engine(f"sqlite+aiosqlite:///{tmp_path}/race.db")
    async with engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    maker = async_sessionmaker(engine, expire_on_commit=False, class_=AsyncSession)
    async with maker() as session:
        session.add(BusinessProfile(id=1, name="Test"))
        await session.commit()
        quote_id = (await _quote(session)).id

    async def answer(name):
        async with maker() as session:
            quote = await session.get(Invoice, quote_id)
            terms = await quote_terms(session, quote)
            await barrier.wait()
            return await record_response(session, quote, ACCEPTED, terms, name=name)

    barrier = asyncio.Barrier(5)
    outcomes = await asyncio.gather(*(answer(f"Client {n}") for n in range(5)))

    async with maker() as session:
        events = [e for e in await list_events(session, quote_id) if e["type"] == "quote_accepted"]
    await engine.dispose()
    assert outcomes.count("recorded") == 1
    assert len(events) == 1


@pytest.mark.asyncio
async def test_mcp_creates_reads_and_replaces_the_link(mcp_db):
    invoice = await invoice_tools.create_invoice(items=[LINE], document_type="quote")
    with pytest.raises(ToolError, match="base URL"):
        await client_link_tools.create_client_link(invoice["id"])

    async with db.async_session_maker() as session:
        (await BusinessProfile.get_or_create(session)).app_base_url = BASE
        await session.commit()
    first = await client_link_tools.create_client_link(invoice["id"])
    assert first["url"].startswith(f"{BASE}/pay/")
    assert first["can_pay"] is False
    assert await client_link_tools.create_client_link(invoice["id"]) == first

    second = await client_link_tools.replace_client_link(invoice["id"])
    assert second["url"] != first["url"]
    read = await invoice_tools.get_invoice(invoice["id"])
    assert read["payment_link_url"] == second["url"]

    profile = await profile_tools.update_business_profile(client_links_enabled=True)
    assert profile["client_links_enabled"] is True
