import pytest


class TestSearchEndpoints:
    """Tests for search API endpoints."""

    @pytest.mark.asyncio
    async def test_search_empty_query(self, test_client):
        response = await test_client.get("/api/search?q=")
        assert response.status_code == 200

        data = response.json()
        assert data["invoices"] == []
        assert data["clients"] == []

    @pytest.mark.asyncio
    async def test_search_clients_by_name(self, test_client):
        await test_client.post(
            "/api/clients", json={"name": "UniqueSearchName", "business_name": "Search Corp"}
        )

        response = await test_client.get("/api/search?q=UniqueSearchName")
        assert response.status_code == 200

        data = response.json()
        assert len(data["clients"]) >= 1
        assert any("UniqueSearchName" in c.get("name", "") for c in data["clients"])

    @pytest.mark.asyncio
    async def test_search_invoices(self, test_client):
        create_response = await test_client.post("/api/invoices", json={})
        invoice_number = create_response.json()["invoice_number"]

        # The first 8 chars of an invoice number are date-based.
        search_term = invoice_number[:8]
        response = await test_client.get(f"/api/search?q={search_term}")
        assert response.status_code == 200

        data = response.json()
        assert "invoices" in data

    @pytest.mark.asyncio
    async def test_search_with_limit(self, test_client):
        for i in range(5):
            await test_client.post(
                "/api/clients", json={"name": f"LimitTest{i}", "business_name": "Limit Corp"}
            )

        response = await test_client.get("/api/search?q=LimitTest&limit=2")
        assert response.status_code == 200

        data = response.json()
        assert len(data["clients"]) <= 2


class TestEmailEndpoints:
    """Tests for email/SMTP API endpoints."""

    @pytest.mark.asyncio
    async def test_get_smtp_settings_empty(self, test_client):
        response = await test_client.get("/api/settings/smtp")
        assert response.status_code == 200

        data = response.json()
        assert "smtp_host" in data
        assert "smtp_enabled" in data

    @pytest.mark.asyncio
    async def test_update_smtp_settings(self, test_client):
        response = await test_client.put(
            "/api/settings/smtp",
            json={
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "smtp_username": "user@example.com",
                "smtp_password": "secret123",
                "smtp_use_tls": True,
                "smtp_from_email": "invoices@example.com",
            },
        )
        assert response.status_code == 200

        data = response.json()
        assert data["smtp_host"] == "smtp.example.com"
        assert data["smtp_port"] == 587
        # Password is never exposed, only smtp_password_set indicates if it's set
        assert data["smtp_password_set"] is True

    @pytest.mark.asyncio
    async def test_get_smtp_password_set_flag(self, test_client):
        await test_client.put(
            "/api/settings/smtp",
            json={"smtp_password": "mysecretpassword"},
        )

        response = await test_client.get("/api/settings/smtp")
        assert response.status_code == 200

        data = response.json()
        assert data["smtp_password_set"] is True
        assert "smtp_password" not in data

    @pytest.mark.asyncio
    async def test_stored_password_is_not_sent_to_a_new_destination(self, test_client):
        """A caller that cannot read the password must not be able to redirect it."""
        await test_client.put(
            "/api/settings/smtp",
            json={
                "smtp_host": "smtp.example.com",
                "smtp_port": 587,
                "smtp_username": "me",
                "smtp_password": "secret",
                "smtp_use_tls": True,
            },
        )

        for change in (
            {"smtp_host": "mx.attacker.test"},
            {"smtp_port": 25},
            {"smtp_username": "other"},
            {"smtp_use_tls": False},
        ):
            response = await test_client.put("/api/settings/smtp", json=change)
            assert response.status_code == 400, change
            assert "Re-enter the SMTP password" in response.json()["detail"]

        # Resending unchanged values (what the settings form does) is fine.
        unchanged = await test_client.put(
            "/api/settings/smtp",
            json={"smtp_host": "smtp.example.com", "smtp_port": 587, "smtp_use_tls": True},
        )
        assert unchanged.status_code == 200
        moved = await test_client.put(
            "/api/settings/smtp",
            json={"smtp_host": "mx.new.test", "smtp_password": "new-secret"},
        )
        assert moved.status_code == 200
        assert moved.json()["smtp_host"] == "mx.new.test"

    @pytest.mark.asyncio
    async def test_send_invoice_email_no_smtp(self, test_client):
        create_response = await test_client.post("/api/invoices", json={})
        invoice_id = create_response.json()["id"]

        response = await test_client.post(
            f"/api/invoices/{invoice_id}/send-email",
            json={"recipient_email": "test@example.com"},
        )
        assert response.status_code == 400


class TestReminderEndpoint:
    @pytest.mark.asyncio
    async def test_send_reminder_maps_failures(self, test_client):
        missing = await test_client.post("/api/invoices/99999/send-reminder")
        assert missing.status_code == 404

        invoice_id = (await test_client.post("/api/invoices", json={})).json()["id"]
        refused = await test_client.post(f"/api/invoices/{invoice_id}/send-reminder")
        assert refused.status_code == 400

    @pytest.mark.asyncio
    async def test_client_email_is_checked_when_it_is_typed(self, test_client):
        bad = await test_client.post("/api/clients", json={"name": "A", "email": "a@b"})
        assert bad.status_code == 400
        assert "Invalid email address format" in bad.json()["detail"]

        created = await test_client.post(
            "/api/clients", json={"name": "A", "email": "a@b.com; c@b.com"}
        )
        assert created.status_code == 201
        client_id = created.json()["id"]
        changed = await test_client.put(f"/api/clients/{client_id}", json={"email": "nope"})
        assert changed.status_code == 400

    @pytest.mark.asyncio
    async def test_a_client_with_an_old_bad_email_stays_editable(self, test_client):
        import invoice_machine.database as db
        from invoice_machine.database import Client

        async with db.async_session_maker() as session:
            client = Client(name="Old", email="see notes")
            session.add(client)
            await session.commit()
            client_id = client.id

        response = await test_client.put(
            f"/api/clients/{client_id}", json={"name": "New", "email": "see notes"}
        )
        assert response.status_code == 200
