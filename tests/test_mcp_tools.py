"""MCP tool-layer tests.

These call the decorated tool functions directly against a temp DB, exercising
the same code paths Claude Desktop / the bot would.
"""

import pytest
from mcp.server.mcpserver.exceptions import ToolError

from invoice_machine.mcp import (
    analytics_tools,
    client_tools,
    email_tools,
    invoice_tools,
    payment_tools,
    profile_tools,
    recurring_tools,
    search_tools,
)
from invoice_machine.mcp.confirmations import Confirmation


@pytest.mark.asyncio
async def test_client_crud_roundtrip(mcp_db):
    created = await client_tools.create_client(name="Jane Doe", business_name="Acme")
    client_id = created["id"]

    listed = await client_tools.list_clients()
    assert any(c["id"] == client_id for c in listed)

    updated = await client_tools.update_client(client_id, name="Jane Smith")
    assert updated["name"] == "Jane Smith"

    assert await client_tools.delete_client(client_id) is True


@pytest.mark.asyncio
async def test_invoice_create_and_fractional_item(mcp_db):
    client = await client_tools.create_client(name="Hours Client")
    invoice = await invoice_tools.create_invoice(
        client_id=client["id"],
        items=[{"description": "Setup", "quantity": 1, "unit_price": 100}],
    )
    invoice_id = invoice["id"]
    assert invoice["total"] == "100.00"

    item = await invoice_tools.add_invoice_item(
        invoice_id, "Consulting", quantity=1.5, unit_price=100, unit_type="hours"
    )
    assert item["quantity"] == "1.5"
    assert item["total"] == "150.00"

    full = await invoice_tools.get_invoice(invoice_id)
    assert full["total"] == "250.00"


@pytest.mark.asyncio
async def test_invoice_create_inherits_business_tax_default(mcp_db):
    await profile_tools.update_business_profile(default_tax_enabled=True, default_tax_rate=10)
    client = await client_tools.create_client(name="Taxed")
    invoice = await invoice_tools.create_invoice(
        client_id=client["id"],
        items=[{"description": "x", "quantity": 1, "unit_price": 200}],
    )
    assert invoice["tax_enabled"] is True
    assert invoice["tax_amount"] == "20.00"
    assert invoice["total"] == "220.00"


@pytest.mark.asyncio
async def test_update_business_profile_rejects_bad_accent_color(mcp_db):
    with pytest.raises(ToolError):
        await profile_tools.update_business_profile(accent_color="red}*{x:url(file:///etc/passwd)}")

    ok = await profile_tools.update_business_profile(accent_color="#0891b2")
    assert ok["accent_color"] == "#0891b2"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "bad",
    [
        {"default_payment_terms_days": 10_000},
        {"smtp_port": 70_000},
        {"default_tax_rate": 101},
        {"email_subject_template": "x" * 501},
    ],
)
async def test_update_business_profile_applies_rest_bounds(mcp_db, bad):
    with pytest.raises(ToolError):
        await profile_tools.update_business_profile(**bad)


@pytest.mark.asyncio
async def test_update_business_profile_keeps_smtp_password_at_its_server(mcp_db):
    await profile_tools.update_business_profile(
        smtp_host="smtp.example.com", smtp_username="me", smtp_password="secret"
    )

    for redirect in ({"smtp_host": "mx.attacker.test"}, {"smtp_use_tls": False}):
        with pytest.raises(ToolError, match="Re-enter the SMTP password"):
            await profile_tools.update_business_profile(**redirect)

    moved = await profile_tools.update_business_profile(
        smtp_host="smtp2.example.com", smtp_password="new-secret"
    )
    assert moved["smtp_host"] == "smtp2.example.com"


@pytest.mark.asyncio
async def test_list_invoices_document_type_filter(mcp_db):
    client = await client_tools.create_client(name="Mixed")
    await invoice_tools.create_invoice(
        client_id=client["id"],
        document_type="invoice",
        items=[{"description": "inv", "quantity": 1, "unit_price": 10}],
    )
    await invoice_tools.create_invoice(
        client_id=client["id"],
        document_type="quote",
        items=[{"description": "quo", "quantity": 1, "unit_price": 20}],
    )

    quotes = await invoice_tools.list_invoices(document_type="quote")
    assert len(quotes) == 1
    assert quotes[0]["document_type"] == "quote"


@pytest.mark.asyncio
async def test_recurring_schedule_validates_items(mcp_db):
    client = await client_tools.create_client(name="Retainer")
    # A bad unit_price must be rejected at save time, not at generation time.
    with pytest.raises(ToolError):
        await recurring_tools.create_recurring_schedule(
            client_id=client["id"],
            name="Bad",
            frequency="monthly",
            items=[{"description": "x", "quantity": 1, "unit_price": "not-a-number"}],
        )

    good = await recurring_tools.create_recurring_schedule(
        client_id=client["id"],
        name="Good",
        frequency="monthly",
        schedule_day=15,
        items=[{"description": "Retainer", "quantity": 1, "unit_price": 500}],
    )
    # Calling the tool directly bypasses the MCP layer that would resolve the
    # confirmation by asking the client, so supply it.
    triggered = await recurring_tools.trigger_recurring_schedule(
        good["id"], Confirmation(confirm=True)
    )
    assert triggered["success"] is True


@pytest.mark.asyncio
async def test_client_invoice_context_excludes_quotes_and_scopes_currency(mcp_db):
    client = await client_tools.create_client(name="Ctx")
    inv = await invoice_tools.create_invoice(
        client_id=client["id"],
        document_type="invoice",
        items=[{"description": "billed", "quantity": 1, "unit_price": 300}],
    )
    await invoice_tools.update_invoice(inv["id"], status="sent")
    await invoice_tools.create_invoice(
        client_id=client["id"],
        document_type="quote",
        items=[{"description": "quote", "quantity": 1, "unit_price": 999}],
    )

    ctx = await analytics_tools.get_client_invoice_context(client["id"], limit=1)
    assert ctx["statistics"]["total_billed"] == "300.00"
    assert ctx["statistics"]["invoice_count"] == 1
    assert ctx["statistics"]["average_invoice"] == "300.00"
    # The newest document is the quote; the recent list must still hold the invoice.
    assert [inv["invoice_number"] for inv in ctx["recent_invoices"]] == [inv["invoice_number"]]


@pytest.mark.asyncio
async def test_email_templates_roundtrip_and_search(mcp_db):
    updated = await email_tools.update_email_templates(email_subject_template="Hi {client_name}")
    assert updated["email_subject_template"] == "Hi {client_name}"

    await client_tools.create_client(name="Searchable Co", business_name="Searchable Co")
    results = await search_tools.search("Searchable")
    assert any(
        "Searchable" in (c.get("business_name") or c.get("name") or "") for c in results["clients"]
    )


@pytest.mark.asyncio
async def test_missing_records_raise_tool_errors(mcp_db):
    from invoice_machine.mcp import analytics_tools, document_tools, export_tools

    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await document_tools.generate_pdf(99999)
    with pytest.raises(ToolError, match="Client 99999 not found"):
        await analytics_tools.get_client_invoice_context(99999)
    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await invoice_tools.get_invoice(99999)
    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await invoice_tools.update_invoice(99999, notes="x")
    with pytest.raises(ToolError, match="Invoice item 99999 not found"):
        await invoice_tools.update_invoice_item(99999, description="x")
    with pytest.raises(ToolError, match="Client 99999 not found"):
        await client_tools.get_client(99999)
    with pytest.raises(ToolError, match="Client 99999 not found"):
        await client_tools.update_client(99999, name="x")
    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await payment_tools.list_payments(99999)
    with pytest.raises(ToolError, match="Unknown export kind"):
        await export_tools.export_csv(kind="bogus")
    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await invoice_tools.add_invoice_item(99999, "x", 1, 1)
    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await email_tools.send_invoice_email(99999, Confirmation(confirm=True))
    with pytest.raises(ToolError, match="Schedule 99999 not found"):
        await recurring_tools.trigger_recurring_schedule(99999, Confirmation(confirm=True))


@pytest.mark.asyncio
async def test_service_validation_errors_reach_the_client_as_tool_errors(mcp_db):
    client = await client_tools.create_client(name="Quoted")
    quote = await invoice_tools.create_invoice(
        client_id=client["id"],
        document_type="quote",
        items=[{"description": "x", "quantity": 1, "unit_price": "10"}],
    )
    with pytest.raises(ToolError, match="quote"):
        await payment_tools.record_payment(quote["id"], amount="10.00", idempotency_key="k-1")


@pytest.mark.asyncio
async def test_recurring_schedule_lifecycle(mcp_db):
    client = await client_tools.create_client(name="Retainer")
    created = await recurring_tools.create_recurring_schedule(
        client_id=client["id"],
        name="Monthly",
        frequency="monthly",
        schedule_day=1,
        items=[{"description": "Retainer", "quantity": 1, "unit_price": 500}],
    )
    sid = created["id"]

    assert [s["id"] for s in await recurring_tools.list_recurring_schedules()] == [sid]
    assert (await recurring_tools.get_recurring_schedule(sid))["name"] == "Monthly"
    with pytest.raises(ToolError, match="Schedule 99999 not found"):
        await recurring_tools.get_recurring_schedule(99999)

    updated = await recurring_tools.update_recurring_schedule(
        sid,
        name="Monthly v2",
        payment_terms_days=14,
        notes="n",
        use_default_notes=False,
        items=[{"description": "Retainer", "quantity": 2, "unit_price": 250}],
        next_invoice_date="2030-01-01",
        show_payment_instructions=True,
        auto_email_enabled=False,
        tax_enabled=True,
        tax_rate=8.5,
        tax_name="VAT",
    )
    assert updated["name"] == "Monthly v2"
    assert updated["payment_terms_days"] == 14
    assert updated["next_invoice_date"] == "2030-01-01"
    with pytest.raises(ToolError, match="Schedule 99999 not found"):
        await recurring_tools.update_recurring_schedule(99999, name="x")

    assert await recurring_tools.pause_recurring_schedule(sid) is True
    assert (await recurring_tools.get_recurring_schedule(sid))["is_active"] in (0, False)
    assert await recurring_tools.resume_recurring_schedule(sid) is True
    assert await recurring_tools.delete_recurring_schedule(sid) is True
    assert await recurring_tools.list_recurring_schedules() == []


@pytest.mark.asyncio
async def test_list_trash_and_generate_pdf(mcp_db, monkeypatch):
    from invoice_machine.mcp import document_tools

    client = await client_tools.create_client(name="Trashed Co")
    invoice = await invoice_tools.create_invoice(
        client_id=client["id"],
        items=[{"description": "x", "quantity": 1, "unit_price": "10"}],
    )

    async def fake_render(session, inv):
        return "fake.pdf"

    monkeypatch.setattr("invoice_machine.pdf.generator.generate_pdf", fake_render)
    result = await document_tools.generate_pdf(invoice["id"])
    assert result["invoice_id"] == invoice["id"]
    assert result["pdf_url"].endswith(f"/api/invoices/{invoice['id']}/pdf")
    assert result["generated_at"]

    other = await client_tools.create_client(name="Gone Co")
    assert await invoice_tools.delete_invoice(invoice["id"]) is True
    assert await client_tools.delete_client(other["id"]) is True

    trash = await document_tools.list_trash()
    kinds = {(t["type"], t["id"]) for t in trash}
    assert ("invoice", invoice["id"]) in kinds
    assert ("client", other["id"]) in kinds
    assert all("days_until_purge" in t for t in trash)


@pytest.mark.asyncio
async def test_bearer_auth_wrapper(monkeypatch):
    from invoice_machine.mcp.server import BearerAuth

    seen = []

    async def inner(scope, receive, send):
        seen.append(scope["type"])

    sent = []

    async def send(message):
        sent.append(message)

    async def receive():
        return {"type": "http.request", "body": b""}

    app = BearerAuth(inner)
    await app({"type": "lifespan"}, receive, send)
    assert seen == ["lifespan"]

    async def deny(request):
        return False

    monkeypatch.setattr("invoice_machine.api.mcp.verify_mcp_auth", deny)
    scope = {"type": "http", "method": "POST", "path": "/mcp", "headers": [], "query_string": b""}
    await app(scope, receive, send)
    assert sent[0]["status"] == 401
    assert seen == ["lifespan"]

    async def allow(request):
        return True

    monkeypatch.setattr("invoice_machine.api.mcp.verify_mcp_auth", allow)
    await app(scope, receive, send)
    assert seen == ["lifespan", "http"]


@pytest.mark.asyncio
async def test_schema_bootstrap_runs_once(monkeypatch):
    from invoice_machine.mcp import context

    calls = []

    async def fake_ensure(*, apply_migrations):
        calls.append(apply_migrations)

    monkeypatch.setattr(context, "ensure_database_schema", fake_ensure)
    monkeypatch.setattr(context, "_schema_initialized", False)
    await context.ensure_mcp_schema_initialized()
    await context.ensure_mcp_schema_initialized()
    assert calls == [True]


def test_main_runs_the_stdio_transport(monkeypatch):
    from unittest.mock import MagicMock

    from invoice_machine.mcp import server

    run = MagicMock()
    monkeypatch.setattr(server.mcp, "run", run)
    server.main()

    assert run.called


@pytest.mark.asyncio
async def test_download_pdf_returns_embedded_pdf(mcp_db, monkeypatch, tmp_path):
    """A model can fetch the PDF bytes over MCP, not just a cookie-gated URL."""
    import base64

    from mcp.client import Client

    from invoice_machine.mcp import document_tools
    from invoice_machine.mcp.server import mcp

    monkeypatch.setattr(document_tools.settings, "data_dir", tmp_path)
    client = await client_tools.create_client(name="Pdf Co")
    invoice = await invoice_tools.create_invoice(
        client_id=client["id"],
        items=[{"description": "x", "quantity": 1, "unit_price": "10"}],
    )

    async def fake_render(session, inv):
        (tmp_path / "pdfs").mkdir(exist_ok=True)
        (tmp_path / "pdfs" / "fake.pdf").write_bytes(b"%PDF-1.7 fake")
        return "pdfs/fake.pdf"

    monkeypatch.setattr("invoice_machine.pdf.generator.generate_pdf", fake_render)

    async with Client(mcp) as mcp_client:
        result = await mcp_client.call_tool("download_pdf", {"invoice_id": invoice["id"]})

    assert not result.is_error
    resource = result.content[1].resource
    assert resource.mime_type == "application/pdf"
    assert base64.b64decode(resource.blob) == b"%PDF-1.7 fake"

    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await document_tools.download_pdf(99999)


async def _call(name: str, arguments: dict):
    """Call a tool the way a model does, so argument validation runs."""
    from mcp.client import Client

    from invoice_machine.mcp.server import mcp

    async with Client(mcp) as mcp_client:
        return await mcp_client.call_tool(name, arguments)


@pytest.mark.asyncio
async def test_omitted_currency_follows_client_then_business(mcp_db):
    await profile_tools.update_business_profile(default_currency_code="GBP")
    items = [{"description": "Design", "unit_price": 1000}]
    moreau = await client_tools.create_client(name="Moreau", preferred_currency="eur")
    assert moreau["preferred_currency"] == "EUR"

    async def billed_in(**fields):
        return (await invoice_tools.create_invoice(items=items, **fields))["currency_code"]

    assert await billed_in(client_id=moreau["id"]) == "EUR"
    assert await billed_in() == "GBP"
    assert await billed_in(client_id=moreau["id"], currency_code="usd") == "USD"

    schedule = await recurring_tools.create_recurring_schedule(
        client_id=moreau["id"], name="R", frequency="monthly", items=items
    )
    assert schedule["currency_code"] == "EUR"

    cleared = await client_tools.update_client(moreau["id"], preferred_currency="")
    assert cleared["preferred_currency"] is None
    assert await billed_in(client_id=moreau["id"]) == "GBP"
    with pytest.raises(ToolError, match="3-letter"):
        await client_tools.update_client(moreau["id"], preferred_currency="US Dollars")


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "extra"),
    [
        ("create_invoice", {}),
        ("create_recurring_schedule", {"name": "R", "frequency": "monthly"}),
        ("update_recurring_schedule", {}),
    ],
)
async def test_misnamed_line_item_keys_are_refused(mcp_db, tool, extra):
    """A model that sends `rate` must hear about it, not bill $0.00."""
    client = await client_tools.create_client(name="Acme")
    schedule = await recurring_tools.create_recurring_schedule(
        client_id=client["id"],
        name="Existing",
        frequency="monthly",
        items=[{"description": "x", "unit_price": 1}],
    )
    owner = {"schedule_id": schedule["id"]} if "update" in tool else {"client_id": client["id"]}

    result = await _call(
        tool, {**owner, **extra, "items": [{"description": "Consulting", "rate": 150}]}
    )

    assert result.is_error
    assert "unit_price" in result.content[0].text
    assert "rate" in result.content[0].text
    assert await invoice_tools.list_invoices() == []


@pytest.mark.asyncio
async def test_line_item_schema_names_its_fields(mcp_db):
    from mcp.client import Client

    from invoice_machine.mcp.server import mcp

    async with Client(mcp) as mcp_client:
        tools = {tool.name: tool for tool in (await mcp_client.list_tools()).tools}

    for name in ("create_invoice", "create_recurring_schedule", "update_recurring_schedule"):
        line_item = tools[name].input_schema["$defs"]["LineItemIn"]
        assert line_item["required"] == ["description", "unit_price"]
        assert line_item["additionalProperties"] is False

    created = await _call(
        "create_invoice",
        {"items": [{"description": "Work", "quantity": "1.5", "unit_price": "99.99"}]},
    )
    assert not created.is_error
    assert created.structured_content["total"] == "149.99"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("tool", "arguments"),
    [
        ("get_invoice", {"invoice_id": 2**63}),
        ("create_invoice", {"client_id": 2**63}),
        ("create_invoice", {"items": [{"description": "x", "unit_price": 1e30}]}),
        ("create_invoice", {"issue_date": "9999-12-31"}),
        ("get_recurring_schedule", {"schedule_id": 2**63}),
    ],
)
async def test_out_of_range_input_explains_itself(mcp_db, tool, arguments):
    result = await _call(tool, arguments)
    assert result.is_error
    text = result.content[0].text
    assert any(reason in text for reason in ("out of range", "too large", "too far")), text


@pytest.mark.asyncio
async def test_dates_default_to_the_business_day(mcp_db, monkeypatch):
    """8pm on Dec 31 in New York is already 2027 in UTC."""
    from datetime import UTC, datetime

    import invoice_machine.database as db
    from invoice_machine.database import BusinessProfile

    async with db.async_session_maker() as session:
        (await BusinessProfile.get_or_create(session)).business_timezone = "America/New_York"
        await session.commit()

    def now():
        return datetime(2027, 1, 1, 1, 0, tzinfo=UTC)

    for module in ("reminders", "invoices", "payments"):
        monkeypatch.setattr(f"invoice_machine.service.{module}.utc_now", now)

    items = [{"description": "Work", "unit_price": 100}]
    invoice = await invoice_tools.create_invoice(items=items)
    assert invoice["issue_date"] == "2026-12-31"
    await invoice_tools.update_invoice(invoice["id"], status="sent")
    paid = await payment_tools.record_payment(invoice["id"], 100, "new-years-eve")
    assert paid["payment"]["payment_date"] == "2026-12-31"

    quote = await invoice_tools.create_invoice(items=items, document_type="quote")
    converted = await invoice_tools.convert_quote_to_invoice(quote["id"])
    assert converted["invoice"]["issue_date"] == "2026-12-31"

    assert (await payment_tools.get_aging_report())["as_of"] == "2026-12-31"
    revenue = await analytics_tools.get_revenue_summary()
    assert revenue["period"] == "2026-01-01 to 2026-12-31"


@pytest.mark.asyncio
async def test_invoice_activity(mcp_db):
    import invoice_machine.database as db
    from invoice_machine.service.events import EMAIL_FAILED, record_event

    invoice = await invoice_tools.create_invoice(items=[{"description": "x", "unit_price": 1}])
    async with db.async_session_maker() as session:
        await record_event(session, invoice["id"], EMAIL_FAILED, error="connection refused")
        await session.commit()

    result = await _call("get_invoice_activity", {"invoice_id": invoice["id"]})
    latest = result.structured_content["result"][0]
    assert latest["type"] == "email_failed"
    assert latest["detail"] == {"error": "connection refused"}

    with pytest.raises(ToolError, match="Invoice 99999 not found"):
        await invoice_tools.get_invoice_activity(99999)
