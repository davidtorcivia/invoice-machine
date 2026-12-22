"""REST recurring routes: defaults resolve like the MCP tools, and bad input is a 4xx."""

import pytest

ITEMS = [{"description": "Retainer", "quantity": 1, "unit_price": "100"}]


async def _create(test_client, **fields):
    return await test_client.post(
        "/api/recurring",
        json={"name": "Retainer", "frequency": "monthly", "line_items": ITEMS, **fields},
    )


@pytest.mark.asyncio
async def test_omitted_fields_resolve_from_the_client_and_first_date(test_client):
    client = await test_client.post(
        "/api/clients", json={"name": "Moreau", "preferred_currency": "EUR"}
    )
    created = await _create(
        test_client, client_id=client.json()["id"], next_invoice_date="2030-01-20"
    )

    assert created.status_code == 201
    assert created.json()["currency_code"] == "EUR"
    assert created.json()["schedule_day"] == 20


@pytest.mark.asyncio
async def test_empty_line_items_are_a_400(test_client):
    client_id = (await test_client.post("/api/clients", json={"name": "Acme"})).json()["id"]

    created = await _create(test_client, client_id=client_id, line_items=[])
    assert created.status_code == 400
    assert "line item" in created.json()["detail"]


@pytest.mark.asyncio
async def test_ids_beyond_64_bits_are_a_422(test_client):
    huge = 2**63
    assert (await _create(test_client, client_id=huge)).status_code == 422
    assert (await test_client.get(f"/api/recurring?client_id={huge}")).status_code == 422
    for method, path in [
        ("GET", ""),
        ("PUT", ""),
        ("DELETE", ""),
        ("POST", "/pause"),
        ("POST", "/resume"),
        ("POST", "/trigger"),
    ]:
        response = await test_client.request(
            method, f"/api/recurring/{huge}{path}", json={} if method == "PUT" else None
        )
        assert response.status_code == 422, (method, path)


@pytest.mark.asyncio
async def test_absurd_price_is_a_4xx(test_client):
    client_id = (await test_client.post("/api/clients", json={"name": "Acme"})).json()["id"]
    created = await _create(
        test_client, client_id=client_id, line_items=[{"description": "x", "unit_price": "1e30"}]
    )
    assert created.status_code in (400, 422)
    assert "too large" in created.text
