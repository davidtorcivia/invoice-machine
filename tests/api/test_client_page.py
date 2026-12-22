"""The page behind a client link, and answering a quote on it."""

import asyncio
import re
from datetime import timedelta

import pytest
from httpx import ASGITransport, AsyncClient

import invoice_machine.database as db
from invoice_machine.database import Invoice
from invoice_machine.email import EmailService, _sanitize_header
from invoice_machine.main import app
from invoice_machine.service.reminders import business_today

BASE = "https://inv.example"


def _public_client():
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _document(test_client, *, status="sent", **fields):
    """An issued document with a client link: its id and the link's path."""
    await test_client.put("/api/profile", json={"app_base_url": BASE})
    created = await test_client.post(
        "/api/invoices",
        json={
            "items": [{"description": "Work", "quantity": 2, "unit_price": "100.00"}],
            **fields,
        },
    )
    assert created.status_code == 201, created.text
    document_id = created.json()["id"]
    if status:
        await test_client.put(f"/api/invoices/{document_id}", json={"status": status})
    link = await test_client.post(f"/api/invoices/{document_id}/client-link")
    assert link.status_code == 200, link.text
    return document_id, link.json()["url"].removeprefix(BASE)


async def _quote(test_client, **fields):
    return await _document(test_client, document_type="quote", **fields)


def _terms(page) -> str:
    match = re.search(r'name="terms" value="(\w+)"', page.text)
    assert match, "the quote cannot be answered"
    return match[1]


async def _answer(path, action="accept", **data):
    """Open the page and answer the quote, as a client would."""
    async with _public_client() as client:
        data["terms"] = _terms(await client.get(path))
        return await client.post(f"{path}/{action}", data=data, follow_redirects=True)


async def _today():
    async with db.async_session_maker() as session:
        return await business_today(session)


async def _events(test_client, document_id, prefix=""):
    events = (await test_client.get(f"/api/invoices/{document_id}/events")).json()
    return [event for event in events if event["type"].startswith(prefix)]


@pytest.mark.asyncio
async def test_the_page_shows_the_document_and_nothing_that_runs_or_leaks(test_client):
    await test_client.put(
        "/api/profile",
        json={"business_name": "<script>alert(1)</script>", "accent_color": "#fde047"},
    )
    document_id, path = await _document(
        test_client,
        notes="<img src=x onerror=alert(1)>",
        client_reference="PO-9",
        tax_enabled=1,
        tax_rate="10",
        tax_name="VAT",
    )
    await test_client.post(f"/api/invoices/{document_id}/payments", json={"amount": "50.00"})

    async with _public_client() as client:
        page = await client.get(path)

    assert page.status_code == 200
    for text in ("Work", "PO-9", "VAT (10%)", "$220.00", "$50.00", "$170.00"):
        assert text in page.text
    assert "<script" not in page.text
    assert "<img src=x" not in page.text
    assert f"/invoices/{document_id}" not in page.text
    assert page.headers["cache-control"] == "no-store, no-transform"
    assert page.headers["referrer-policy"] == "no-referrer"
    assert "noindex" in page.headers["x-robots-tag"]
    policy = page.headers["content-security-policy"]
    assert "default-src 'none'" in policy
    assert "script-src" not in policy
    # A yellow accent stays yellow for rules, but not under white button text.
    assert "--accent: #fde047" in page.text
    assert "--accent-text: #fde047" not in page.text


@pytest.mark.asyncio
async def test_the_pdf_downloads_without_a_login(test_client):
    _, path = await _quote(test_client)
    async with _public_client() as client:
        pdf = await client.get(f"{path}/pdf")
    assert pdf.content.startswith(b"%PDF-")
    assert pdf.headers["cache-control"] == "no-store, no-transform"
    assert "Q-" in pdf.headers["content-disposition"]


@pytest.mark.asyncio
async def test_unknown_replaced_and_trashed_links_look_the_same(test_client):
    replaced_id, replaced = await _document(test_client)
    new = await test_client.post(f"/api/invoices/{replaced_id}/client-link/replace")
    trashed_id, trashed = await _document(test_client)
    await test_client.delete(f"/api/invoices/{trashed_id}")

    async with _public_client() as client:
        paths = ("/pay/nope", replaced, trashed, f"{trashed}/pdf", "/pay/", f"{replaced}/x/y")
        answers = [await client.get(path) for path in paths]
        assert (await client.get(new.json()["url"].removeprefix(BASE))).status_code == 200

    assert {answer.status_code for answer in answers} == {404}
    assert len({answer.text for answer in answers}) == 1


@pytest.mark.asyncio
async def test_a_draft_stays_hidden_until_it_is_issued(test_client):
    quote_id, path = await _quote(test_client, status=None)
    async with _public_client() as client:
        for url in (path, f"{path}/pdf", f"{path}/checkout"):
            hidden = await client.get(url)
            assert hidden.status_code == 404
            assert "Not available yet" in hidden.text
            assert "$200.00" not in hidden.text
        await client.post(f"{path}/accept", data={"name": "Dana", "terms": "x"})
        assert await _events(test_client, quote_id, "quote_") == []

        await test_client.put(f"/api/invoices/{quote_id}", json={"status": "sent"})
        assert "$200.00" in (await client.get(path)).text


@pytest.mark.asyncio
async def test_accepting_records_who_when_and_how_much(test_client):
    quote_id, path = await _quote(test_client)

    page = await _answer(path, name="  Dana\r\nReyes ")

    assert "Accepted by Dana Reyes on" in page.text
    assert "/accept" not in page.text
    quote = (await test_client.get(f"/api/invoices/{quote_id}")).json()
    assert quote["quote_response"] == "accepted"
    assert quote["quote_responded_name"] == "Dana Reyes"
    assert quote["quote_responded_at"]
    # The answer converts nothing and adds no status.
    assert quote["status"] == "sent"
    assert quote["converted_to_invoice_id"] is None
    (event,) = await _events(test_client, quote_id, "quote_")
    assert event["type"] == "quote_accepted"
    assert event["detail"] == {"name": "Dana Reyes", "total": "200.00", "currency_code": "USD"}


@pytest.mark.asyncio
async def test_declining_takes_an_optional_reason(test_client):
    quote_id, path = await _quote(test_client)
    page = await _answer(path, "decline", reason="Too much")
    assert "Declined on" in page.text
    (event,) = await _events(test_client, quote_id, "quote_")
    assert (event["type"], event["detail"]["reason"]) == ("quote_declined", "Too much")

    _, path = await _quote(test_client)
    assert "Declined on" in (await _answer(path, "decline")).text


@pytest.mark.asyncio
async def test_nothing_but_a_named_post_accepts(test_client):
    """Mail scanners follow every link in a message."""
    quote_id, path = await _quote(test_client)
    async with _public_client() as client:
        for url in (f"{path}/accept?name=Bot", f"{path}/decline"):
            assert (await client.get(url)).status_code == 404
    page = await _answer(path, name=" \n ")
    assert "Please enter your name" in page.text
    assert await _events(test_client, quote_id, "quote_") == []


@pytest.mark.asyncio
@pytest.mark.parametrize("closed_by", ["expired", "cancelled", "converted", "trashed"])
async def test_a_closed_quote_takes_no_answer(test_client, closed_by):
    today = await _today()
    quote_id, path = await _quote(
        test_client, issue_date=str(today - timedelta(days=30)), due_date=str(today)
    )
    async with _public_client() as client:
        # Open on its last day, and still open in the client's tab afterwards.
        terms = _terms(await client.get(path))
        if closed_by == "expired":
            await test_client.put(
                f"/api/invoices/{quote_id}", json={"due_date": str(today - timedelta(days=1))}
            )
        elif closed_by == "cancelled":
            await test_client.put(f"/api/invoices/{quote_id}", json={"status": "cancelled"})
        elif closed_by == "converted":
            converted = await test_client.post(f"/api/invoices/{quote_id}/convert")
            assert converted.status_code < 300, converted.text
        else:
            await test_client.delete(f"/api/invoices/{quote_id}")

        page = await client.post(
            f"{path}/accept", data={"name": "Dana", "terms": terms}, follow_redirects=True
        )

    assert "Accepted" not in page.text
    assert 'name="terms"' not in page.text
    async with db.async_session_maker() as session:
        quote = await session.get(Invoice, quote_id)
        assert quote.quote_response is None


@pytest.mark.asyncio
async def test_accepting_terms_that_changed_meanwhile_is_refused(test_client):
    quote_id, path = await _quote(test_client)
    async with _public_client() as client:
        terms = _terms(await client.get(path))
        await test_client.post(
            f"/api/invoices/{quote_id}/items",
            json={"description": "Extra", "quantity": 1, "unit_price": "900"},
        )
        page = await client.post(
            f"{path}/accept", data={"name": "Dana", "terms": terms}, follow_redirects=True
        )
    assert "was updated while you had it open" in page.text
    assert (await test_client.get(f"/api/invoices/{quote_id}")).json()["quote_response"] is None


@pytest.mark.asyncio
async def test_opening_is_noted_once_a_day_and_never_for_the_owner(test_client):
    document_id, path = await _document(test_client)
    before = (await test_client.get(f"/api/invoices/{document_id}")).json()["updated_at"]

    await test_client.get(path)
    assert await _events(test_client, document_id, "link_opened") == []

    async with _public_client() as client:
        await asyncio.gather(*(client.get(path) for _ in range(3)))
    assert len(await _events(test_client, document_id, "link_opened")) == 1
    after = (await test_client.get(f"/api/invoices/{document_id}")).json()["updated_at"]
    assert after == before


@pytest.mark.asyncio
async def test_the_owner_is_emailed_and_a_dead_mail_server_costs_nothing(test_client, monkeypatch):
    sent = []

    async def send(self, to, subject, body):
        sent.append((to, subject, body))
        raise OSError("mail server is down")

    monkeypatch.setattr(EmailService, "send_message", send)

    _, path = await _quote(test_client)
    await _answer(path, name="Dana")
    assert sent == []  # SMTP is off.

    async with db.async_session_maker() as session:
        (await db.BusinessProfile.get(session)).smtp_enabled = 1
        await session.commit()
    quote_id, path = await _quote(test_client)
    page = await _answer(path, "decline", reason="Too much")

    assert page.status_code == 200
    ((to, subject, body),) = sent
    assert to == "test@example.com"
    assert "declined" in subject
    assert "Too much" in body
    assert f"{BASE}/invoices/{quote_id}" in body


@pytest.mark.asyncio
async def test_a_line_break_in_the_clients_name_does_not_lose_the_answer(test_client, monkeypatch):
    """The name goes into the subject, where the mail code refuses line breaks."""
    subjects = []

    def deliver(self, to, subject, body, *args):
        subjects.append(_sanitize_header(subject, "Subject"))
        return []

    monkeypatch.setattr(EmailService, "_send_email_sync", deliver)
    async with db.async_session_maker() as session:
        profile = await db.BusinessProfile.get(session)
        profile.smtp_enabled = 1
        await session.commit()
    created = await test_client.post("/api/clients", json={"business_name": "Acme\r\nBcc: x@y.z"})
    _, path = await _quote(test_client, client_id=created.json()["id"])

    await _answer(path, "decline")

    (subject,) = subjects
    assert subject.endswith("declined by Acme Bcc: x@y.z")


@pytest.mark.asyncio
async def test_a_link_needs_an_address_clients_can_reach(test_client):
    document_id, _ = await _document(test_client)
    await test_client.put("/api/profile", json={"app_base_url": "http://localhost:8080"})
    for action in ("client-link", "client-link/replace"):
        refused = await test_client.post(f"/api/invoices/{document_id}/{action}")
        assert refused.status_code == 400
        assert "base URL" in refused.json()["detail"]


@pytest.mark.asyncio
async def test_a_new_app_address_moves_existing_links(test_client):
    document_id, path = await _document(test_client)
    await test_client.put("/api/profile", json={"app_base_url": "https://new.example/"})
    invoice = (await test_client.get(f"/api/invoices/{document_id}")).json()
    assert invoice["payment_link_url"] == f"https://new.example{path}"
