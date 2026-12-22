"""POST /api/invoices/{id}/duplicate."""

import pytest


async def _invoice(http, **extra):
    client = (await http.post("/api/clients", json={"name": "Acme"})).json()
    items = [{"description": "Design", "quantity": 2, "unit_price": 150, "unit_type": "hours"}]
    body = {"client_id": client["id"], "items": items, "client_reference": "PO-1", **extra}
    return (await http.post("/api/invoices", json=body)).json()


@pytest.mark.asyncio
async def test_duplicate_creates_a_draft_dated_today_or_as_asked(test_client):
    source = await _invoice(test_client, issue_date="2026-01-05")

    today = await test_client.post(f"/api/invoices/{source['id']}/duplicate")
    dated = await test_client.post(
        f"/api/invoices/{source['id']}/duplicate", json={"issue_date": "2026-02-05"}
    )

    assert (today.status_code, dated.status_code) == (201, 201)
    assert today.json()["issue_date"] > "2026-01-05"
    assert dated.json()["invoice_number"] == "20260205-1"
    assert dated.json()["total"] == "300.00"
    assert dated.json()["client_reference"] is None


@pytest.mark.asyncio
async def test_duplicate_explains_a_missing_document_or_client(test_client):
    source = await _invoice(test_client)
    await test_client.delete(f"/api/clients/{source['client_id']}")
    refused = await test_client.post(f"/api/invoices/{source['id']}/duplicate")
    await test_client.delete(f"/api/invoices/{source['id']}")
    missing = await test_client.post(f"/api/invoices/{source['id']}/duplicate")

    assert refused.status_code == 400
    assert "Acme is in the trash" in refused.json()["detail"]
    assert missing.status_code == 404
