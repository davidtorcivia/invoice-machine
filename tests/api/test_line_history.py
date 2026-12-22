"""GET /api/line-history."""

import pytest


@pytest.mark.asyncio
async def test_line_history_endpoint(test_client):
    client = (await test_client.post("/api/clients", json={"name": "Acme"})).json()
    items = [{"description": "Design", "unit_price": 150, "unit_type": "hours"}]
    body = {"client_id": client["id"], "currency_code": "EUR", "items": items}
    source = (await test_client.post("/api/invoices", json=body)).json()
    where = {"client_id": source["client_id"], "currency_code": "EUR"}

    found = await test_client.get("/api/line-history", params={**where, "q": "des"})
    dollars = await test_client.get("/api/line-history", params={**where, "currency_code": "USD"})
    unknown = await test_client.get("/api/line-history", params={"client_id": 999})
    invalid = await test_client.get("/api/line-history", params={"currency_code": "12"})

    assert found.json() == [
        {
            "description": "Design",
            "unit_type": "hours",
            "unit_price": "150.00",
            "currency_code": "EUR",
            "last_used": source["issue_date"],
            "times_used": 1,
            "client_name": "Acme",
            "same_client": True,
        }
    ]
    assert dollars.json() == []
    assert (unknown.status_code, invalid.status_code) == (400, 400)
