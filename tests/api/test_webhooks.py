"""Tests for the Stripe webhook endpoint."""

import hashlib
import hmac
import json
import time
from datetime import UTC, date, datetime, timedelta
from decimal import Decimal

import pytest
import pytest_asyncio

WEBHOOK_SECRET = "whsec_test_secret"


def sign(body: bytes, *, timestamp: int | None = None, secret: str = WEBHOOK_SECRET) -> dict:
    """Build the Stripe-Signature header for a raw body, as Stripe would."""
    timestamp = timestamp if timestamp is not None else int(time.time())
    signature = hmac.new(
        secret.encode(), f"{timestamp}.".encode() + body, hashlib.sha256
    ).hexdigest()
    return {"Stripe-Signature": f"t={timestamp},v1={signature}"}


def checkout_event(
    invoice_id: int,
    *,
    event_id: str,
    currency: str = "usd",
    amount: int = 10000,
    created: int | None = None,
    event_type: str = "checkout.session.completed",
):
    return {
        "id": event_id,
        "type": event_type,
        "created": created if created is not None else int(time.time()),
        "data": {
            "object": {
                "id": "cs_test_1",
                "payment_status": "paid",
                "currency": currency,
                "amount_total": amount,
                "metadata": {"invoice_id": str(invoice_id), "invoice_number": "WH-1"},
            }
        },
    }


@pytest_asyncio.fixture
async def paid_invoice_id(test_client):
    """Enable payments with a known signing secret and return an unpaid invoice id."""
    import invoice_machine.database as db
    from invoice_machine.crypto import encrypt_credential
    from invoice_machine.database import BusinessProfile, Client, Invoice

    async with db.async_session_maker() as session:
        profile = await BusinessProfile.get(session)
        profile.payments_enabled = 1
        profile.stripe_webhook_secret = encrypt_credential(WEBHOOK_SECRET)

        client = Client(name="Webhook Co", email="pay@example.com")
        session.add(client)
        await session.commit()

        invoice = Invoice(
            invoice_number="WH-1",
            client_id=client.id,
            client_name=client.name,
            issue_date=date.today(),
            due_date=date.today() + timedelta(days=30),
            subtotal=Decimal("100.00"),
            total=Decimal("100.00"),
            currency_code="USD",
            status="sent",
        )
        session.add(invoice)
        await session.commit()
        return invoice.id


async def post_event(client, event, **header_kwargs):
    body = json.dumps(event).encode()
    return await client.post(
        "/api/webhooks/stripe", content=body, headers=sign(body, **header_kwargs)
    )


@pytest.mark.asyncio
async def test_valid_event_records_a_payment(test_client, paid_invoice_id):
    import invoice_machine.database as db
    from invoice_machine.service.payments import PaymentService

    response = await post_event(test_client, checkout_event(paid_invoice_id, event_id="evt_1"))

    assert response.status_code == 200
    assert response.json()["handled"] is True
    async with db.async_session_maker() as session:
        payment = await PaymentService.find_by_external_id(session, "stripe", "cs_test_1")
        assert payment is not None
        assert payment.amount == Decimal("100.00")


@pytest.mark.asyncio
async def test_replayed_event_id_is_a_duplicate_no_op(test_client, paid_invoice_id):
    import invoice_machine.database as db
    from invoice_machine.service.payments import PaymentService

    event = checkout_event(paid_invoice_id, event_id="evt_dup")
    await post_event(test_client, event)
    response = await post_event(test_client, event)

    assert response.json() == {"received": True, "handled": True, "duplicate": True}
    async with db.async_session_maker() as session:
        payments = await PaymentService.list_payments(session, invoice_id=paid_invoice_id)
        assert len(payments) == 1


@pytest.mark.asyncio
async def test_two_events_for_one_checkout_record_one_payment(test_client, paid_invoice_id):
    """Stripe can send completed and async_payment_succeeded, with different ids."""
    import invoice_machine.database as db
    from invoice_machine.service.payments import PaymentService

    await post_event(test_client, checkout_event(paid_invoice_id, event_id="evt_a"))
    second = await post_event(
        test_client,
        checkout_event(
            paid_invoice_id,
            event_id="evt_b",
            event_type="checkout.session.async_payment_succeeded",
        ),
    )

    assert second.json()["duplicate"] is True
    async with db.async_session_maker() as session:
        payments = await PaymentService.list_payments(session, invoice_id=paid_invoice_id)
        assert len(payments) == 1


@pytest.mark.asyncio
@pytest.mark.parametrize("event_id", ["evt_old", "evt_new"])
async def test_a_payment_recorded_before_the_upgrade_is_still_a_duplicate(
    test_client, paid_invoice_id, event_id
):
    """Older rows hold the event id in external_id and the session id in reference."""
    import invoice_machine.database as db
    from invoice_machine.service.payments import PaymentService

    async with db.async_session_maker() as session:
        await PaymentService.record_payment(
            session,
            paid_invoice_id,
            amount="100.00",
            provider="stripe",
            external_id="evt_old",
            reference="cs_test_1",
        )

    response = await post_event(test_client, checkout_event(paid_invoice_id, event_id=event_id))

    assert response.json()["duplicate"] is True


@pytest.mark.asyncio
async def test_payment_date_is_the_events_own_time_in_the_business_timezone(
    test_client, paid_invoice_id
):
    """A new year's eve payment must not land in the next tax year."""
    import invoice_machine.database as db
    from invoice_machine.database import BusinessProfile
    from invoice_machine.service.payments import PaymentService

    async with db.async_session_maker() as session:
        profile = await BusinessProfile.get(session)
        profile.business_timezone = "America/Los_Angeles"
        await session.commit()

    # 20:30 on December 31 in Los Angeles, already January 1 in UTC.
    created = int(datetime(2026, 1, 1, 4, 30, tzinfo=UTC).timestamp())
    await post_event(
        test_client, checkout_event(paid_invoice_id, event_id="evt_nye", created=created)
    )

    async with db.async_session_maker() as session:
        (payment,) = await PaymentService.list_payments(session, invoice_id=paid_invoice_id)
        assert payment.payment_date == date(2025, 12, 31)


@pytest.mark.asyncio
async def test_another_apps_checkout_is_ignored(test_client, paid_invoice_id):
    """client_reference_id "1" from a shop on the same account is not our invoice 1."""
    event = checkout_event(paid_invoice_id, event_id="evt_shop")
    event["data"]["object"]["metadata"] = {}
    event["data"]["object"]["client_reference_id"] = str(paid_invoice_id)

    response = await post_event(test_client, event)

    assert response.json()["reason"] == "event not actionable"


@pytest.mark.asyncio
async def test_bad_signature_is_rejected(test_client, paid_invoice_id):
    body = json.dumps(checkout_event(paid_invoice_id, event_id="evt_bad")).encode()
    headers = sign(body, secret="whsec_wrong_secret")

    response = await test_client.post("/api/webhooks/stripe", content=body, headers=headers)

    assert response.status_code == 400
    assert response.json()["detail"] == "Invalid signature"


@pytest.mark.asyncio
async def test_stale_timestamp_is_rejected(test_client, paid_invoice_id):
    response = await post_event(
        test_client,
        checkout_event(paid_invoice_id, event_id="evt_stale"),
        timestamp=int(time.time()) - 1000,
    )

    assert response.status_code == 400


@pytest.mark.asyncio
async def test_currency_mismatch_is_not_recorded(test_client, paid_invoice_id):
    response = await post_event(
        test_client, checkout_event(paid_invoice_id, event_id="evt_eur", currency="eur")
    )

    assert response.json()["reason"] == "currency mismatch"


@pytest.mark.asyncio
async def test_non_actionable_event_is_acknowledged_and_ignored(test_client, paid_invoice_id):
    response = await post_event(
        test_client, {"id": "evt_other", "type": "customer.created", "data": {"object": {}}}
    )

    assert response.json() == {"received": True, "handled": False, "reason": "event not actionable"}


@pytest.mark.asyncio
async def test_unknown_invoice_is_acknowledged_and_logged(test_client, paid_invoice_id):
    response = await post_event(test_client, checkout_event(999999, event_id="evt_missing"))

    assert response.json()["reason"] == "invoice not found"


@pytest.mark.asyncio
async def test_oversized_body_is_refused_before_verification(test_client, paid_invoice_id):
    body = b"x" * (512 * 1024 + 1)

    response = await test_client.post("/api/webhooks/stripe", content=body, headers=sign(body))

    assert response.status_code == 413


@pytest.mark.asyncio
async def test_webhook_is_404_when_payments_are_disabled(test_client):
    response = await post_event(test_client, {"id": "evt_off", "type": "customer.created"})

    assert response.status_code == 404


@pytest.mark.asyncio
async def test_missing_signing_secret_is_503(test_client):
    import invoice_machine.database as db
    from invoice_machine.database import BusinessProfile

    async with db.async_session_maker() as session:
        profile = await BusinessProfile.get(session)
        profile.payments_enabled = 1
        profile.stripe_webhook_secret = None
        await session.commit()

    response = await post_event(test_client, {"id": "evt_nosecret", "type": "customer.created"})

    assert response.status_code == 503


@pytest.mark.asyncio
async def test_unrecordable_payment_is_acknowledged_not_retried(
    test_client, paid_invoice_id, monkeypatch
):
    async def refuse(*args, **kwargs):
        raise ValueError("payment refused")

    monkeypatch.setattr("invoice_machine.service.payments.PaymentService.record_payment", refuse)

    response = await post_event(
        test_client, checkout_event(paid_invoice_id, event_id="evt_bad_amt")
    )

    assert response.status_code == 200
    assert response.json()["reason"] == "could not record payment"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("change", "currency", "reply", "reason"),
    [
        ("cancelled", "usd", "could not record payment", "the invoice was cancelled"),
        ("trashed", "usd", "invoice not found", "the invoice was in the trash"),
        (None, "eur", "currency mismatch", "paid in EUR but the invoice is in USD"),
    ],
)
async def test_money_that_cannot_be_recorded_reaches_the_owner(
    test_client, paid_invoice_id, change, currency, reply, reason
):
    """The checkout was opened before the change. Stripe is told 200, so it never retries."""
    import invoice_machine.database as db
    from invoice_machine.service.events import list_events

    if change == "cancelled":
        await test_client.put(f"/api/invoices/{paid_invoice_id}", json={"status": "cancelled"})
    elif change == "trashed":
        await test_client.delete(f"/api/invoices/{paid_invoice_id}")

    # Delivered twice, then again as the other event Stripe sends for one checkout.
    for event_id, event_type in (
        ("evt_1", "checkout.session.completed"),
        ("evt_1", "checkout.session.completed"),
        ("evt_2", "checkout.session.async_payment_succeeded"),
    ):
        event = checkout_event(
            paid_invoice_id, event_id=event_id, event_type=event_type, currency=currency
        )
        response = await post_event(test_client, event)
        assert response.status_code == 200
        assert response.json() == {"received": True, "handled": False, "reason": reply}

    async with db.async_session_maker() as session:
        events = await list_events(session, paid_invoice_id)
    [unrecorded] = [event for event in events if event["type"] == "payment_unrecorded"]
    assert unrecorded["detail"] == {
        "amount": "100.00",
        "currency_code": currency.upper(),
        "session_id": "cs_test_1",
        "reason": reason,
    }

    [item] = (await test_client.get("/api/analytics/attention")).json()["items"]
    assert (item["invoice_id"], item["kind"]) == (paid_invoice_id, "payment_unrecorded")
    assert item["reason"] == f"Paid online today but not recorded: {reason}"
