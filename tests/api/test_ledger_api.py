"""REST behavior of the ledger rules covered in tests/test_ledger_rules.py."""

import pytest

from invoice_machine.api.export import _batched


async def _create(client, **body):
    body = {"items": [{"description": "Work", "unit_price": "100"}]} | body
    response = await client.post("/api/invoices", json=body)
    assert response.status_code == 201, response.text
    return response.json()


@pytest.mark.parametrize("rate", ["8.875", 0])
async def test_a_client_with_a_tax_rate_does_not_break_the_client_list(test_client, rate):
    """One such client used to make every client list a 500."""
    created = await test_client.post(
        "/api/clients", json={"name": "TaxCo", "tax_enabled": 1, "tax_rate": rate}
    )
    assert created.status_code == 201, created.text
    expected = created.json()["tax_rate"]
    assert float(expected) == float(rate)
    url = f"/api/clients/{created.json()['id']}"

    updated = await test_client.put(url, json={"tax_rate": rate})
    assert updated.json()["tax_rate"] == expected
    assert (await test_client.get(url)).json()["tax_rate"] == expected
    assert (await test_client.get("/api/clients")).json()[0]["tax_rate"] == expected
    page = (await test_client.get("/api/clients/paginated")).json()
    assert page["clients"][0]["tax_rate"] == expected


async def test_client_input_the_service_refuses_is_a_400(test_client):
    created = (await test_client.post("/api/clients", json={"name": "A"})).json()
    for body in ({"tax_rate": "8.8755"}, {"preferred_currency": "€€€"}):
        assert (await test_client.post("/api/clients", json=body)).status_code == 400
        response = await test_client.put(f"/api/clients/{created['id']}", json=body)
        assert response.status_code == 400


async def test_invoice_currency_defaults_to_the_clients(test_client):
    client = await test_client.post("/api/clients", json={"name": "A", "preferred_currency": "eur"})
    client_id = client.json()["id"]
    assert (await _create(test_client, client_id=client_id))["currency_code"] == "EUR"
    explicit = await _create(test_client, client_id=client_id, currency_code="usd")
    assert explicit["currency_code"] == "USD"
    assert (await _create(test_client))["currency_code"] == "USD"


async def test_update_replaces_items_with_the_other_fields(test_client):
    invoice = await _create(test_client)
    url = f"/api/invoices/{invoice['id']}"
    line = invoice["items"][0]

    response = await test_client.put(
        url,
        json={
            "tax_enabled": 1,
            "tax_rate": "8.875",
            "items": [
                {"description": "First", "unit_price": "900", "sort_order": 0},
                {"id": line["id"], "description": "Work", "unit_price": "100", "sort_order": 1},
            ],
        },
    )
    assert response.status_code == 200, response.text
    body = response.json()
    assert [item["description"] for item in body["items"]] == ["First", "Work"]
    assert body["items"][1]["id"] == line["id"]
    assert (body["tax_rate"], body["total"]) == ("8.875", "1088.75")

    other = await _create(test_client)
    foreign = {"id": other["items"][0]["id"], "description": "x", "unit_price": "1"}
    refused = await test_client.put(url, json={"notes": "nope", "items": [foreign]})
    assert refused.status_code == 400
    after = (await test_client.get(url)).json()
    assert (after["total"], after["notes"]) == ("1088.75", None)

    # Omitted means unchanged.
    renamed = await test_client.put(url, json={"notes": "ok"})
    assert len(renamed.json()["items"]) == 2


async def test_invoice_history_and_delivery_fields(test_client):
    invoice = await _create(test_client)
    assert invoice["is_overdue"] is False
    for field in ("first_sent_at", "quote_response", "quote_responded_at", "quote_responded_name"):
        assert invoice[field] is None

    await test_client.put(f"/api/invoices/{invoice['id']}", json={"status": "sent"})
    events = (await test_client.get(f"/api/invoices/{invoice['id']}/events")).json()
    assert [event["type"] for event in events] == ["status_changed", "created"]
    assert events[0]["detail"] == {"from": "draft", "to": "sent"}
    assert (await test_client.get("/api/invoices/999/events")).status_code == 404


async def test_past_due_invoices_are_listed_as_overdue_at_once(test_client):
    late = await _create(test_client, issue_date="2020-01-01", due_date="2020-02-01")
    await test_client.put(f"/api/invoices/{late['id']}", json={"status": "sent"})

    overdue = (await test_client.get("/api/invoices/paginated?status=overdue")).json()
    assert [(row["id"], row["is_overdue"]) for row in overdue["items"]] == [(late["id"], True)]
    assert (await test_client.get("/api/invoices?status=sent")).json() == []


async def test_out_of_range_numbers_are_refused_not_crashed_on(test_client):
    invoice = await _create(test_client)
    huge = 2**63
    line = {"description": "x", "unit_price": "1e30"}
    base = f"/api/invoices/{invoice['id']}"
    requests = [
        ("GET", f"/api/invoices/{huge}", None),
        ("GET", f"/api/invoices/{huge}/events", None),
        ("GET", f"/api/invoices/{huge}/payments", None),
        ("GET", f"/api/invoices?client_id={huge}", None),
        ("GET", f"/api/invoices/paginated?page={huge - 1}", None),
        ("GET", f"/api/clients/{huge}", None),
        ("GET", f"/api/clients/paginated?page={huge - 1}", None),
        ("GET", f"/api/analytics/clients?client_id={huge}", None),
        ("DELETE", f"/api/payments/{huge}", None),
        ("POST", "/api/invoices/bulk", {"action": "delete", "invoice_ids": [huge]}),
        ("POST", "/api/invoices", {"client_id": 0}),
        ("POST", "/api/invoices", {"client_id": huge}),
        ("POST", "/api/invoices", {"items": [line]}),
        ("POST", f"{base}/items", line),
        ("PUT", f"{base}/items/{invoice['items'][0]['id']}", {"unit_price": "1e30"}),
        ("PUT", base, {"issue_date": "9999-12-31"}),
        ("PUT", base, {"items": [line]}),
    ]
    for method, url, body in requests:
        response = await test_client.request(method, url, json=body)
        assert response.status_code in (400, 422), (method, url, response.status_code)


async def test_export_rows_are_batched_without_losing_any():
    async def rows():
        for i in range(1201):
            yield f"{i}\n"

    chunks = [chunk async for chunk in _batched(rows())]
    assert len(chunks) == 3
    assert "".join(chunks) == "".join(f"{i}\n" for i in range(1201))
