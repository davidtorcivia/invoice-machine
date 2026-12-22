"""GET /api/analytics/attention."""

from datetime import date, timedelta


async def test_attention_lists_overdue_and_counts_past_the_limit(test_client):
    for days in (40, 50):
        created = await test_client.post(
            "/api/invoices",
            json={
                "issue_date": (date.today() - timedelta(days=days)).isoformat(),
                "payment_terms_days": 10,
                "items": [{"description": "Work", "quantity": 1, "unit_price": 200}],
            },
        )
        await test_client.put(f"/api/invoices/{created.json()['id']}", json={"status": "sent"})

    response = await test_client.get("/api/analytics/attention?limit=1")

    assert response.status_code == 200
    data = response.json()
    assert data["total"] == 2
    [worst] = data["items"]
    assert (worst["kind"], worst["amount"]) == ("overdue_no_email", "200.00")

    assert (await test_client.get("/api/analytics/attention?limit=0")).status_code == 422
