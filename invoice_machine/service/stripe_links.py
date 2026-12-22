"""Stripe hosted payment links for invoices.

Implemented against Stripe's REST API directly rather than the SDK: this app has
a deliberately small dependency set, and the surface used here is two calls plus
webhook signature verification.

Design notes:
- The link printed on PDFs and emails is this app's ``/pay/<token>`` page, which
  creates a Checkout Session for the *outstanding* balance when the client
  clicks. Stripe expires a session within 24 hours, so a session URL can never
  be the shared link, and a partially paid invoice charges only what is left.
- ``payment_method_types`` is never sent, which leaves Stripe's dynamic payment
  methods enabled — the methods shown are controlled from the Stripe Dashboard.
- The API key is stored encrypted and never logged or returned to the client.
"""

from __future__ import annotations

import hashlib
import hmac
import ipaddress
import json
import logging
import secrets
import time
from datetime import UTC, date, datetime
from decimal import Decimal
from urllib.parse import urlparse

import httpx
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.config import get_settings
from invoice_machine.database import BusinessProfile, Invoice
from invoice_machine.service.common import currency_exponent
from invoice_machine.service.reminders import business_now, business_zone
from invoice_machine.utils import utc_now

logger = logging.getLogger(__name__)

STRIPE_API_BASE = "https://api.stripe.com/v1"
# Pinned so a Stripe-side default bump can't silently change response shapes.
STRIPE_API_VERSION = "2026-06-24.dahlia"

_HTTP_TIMEOUT = httpx.Timeout(20.0, connect=10.0)

# Tolerance for webhook timestamp skew, per Stripe's replay-protection guidance.
WEBHOOK_TOLERANCE_SECONDS = 300


class StripeError(Exception):
    """Raised when Stripe rejects a request or is unreachable."""


def to_stripe_amount(amount: Decimal, currency_code: str) -> int:
    """Convert a decimal amount to Stripe's integer minor units.

    Refuses to charge an amount the currency cannot express rather than
    truncating it, so a rounding mistake surfaces as an error instead of a
    silently wrong charge.
    """
    value = Decimal(str(amount))
    if not value.is_finite() or value < 0:
        raise ValueError("Amount must be finite and non-negative")

    exponent = currency_exponent(currency_code)
    scaled = value * (Decimal(10) ** exponent)
    if scaled != scaled.to_integral_value():
        raise ValueError(
            f"{(currency_code or 'USD').upper()} supports at most "
            f"{exponent} decimal place{'s' if exponent != 1 else ''}"
        )
    return int(scaled)


def from_stripe_amount(amount: int, currency_code: str) -> Decimal:
    """Convert Stripe's integer minor units back to a decimal amount."""
    exponent = currency_exponent(currency_code)
    return Decimal(amount) / (Decimal(10) ** exponent)


def get_stripe_secret_key(profile: BusinessProfile) -> str | None:
    """Decrypt the stored Stripe API key, or None when unusable."""
    from invoice_machine.crypto import UnencryptedCredentialError, decrypt_credential

    if not profile.stripe_secret_key:
        return None
    try:
        return decrypt_credential(profile.stripe_secret_key)
    except (ValueError, UnencryptedCredentialError) as exc:
        # Never include the credential itself in the log line.
        logger.error("Stored Stripe API key could not be decrypted: %s", exc)
        return None


def get_stripe_webhook_secret(profile: BusinessProfile) -> str | None:
    """Decrypt the stored Stripe webhook signing secret, or None when unusable."""
    from invoice_machine.crypto import UnencryptedCredentialError, decrypt_credential

    if not profile.stripe_webhook_secret:
        return None
    try:
        return decrypt_credential(profile.stripe_webhook_secret)
    except (ValueError, UnencryptedCredentialError) as exc:
        logger.error("Stored Stripe webhook secret could not be decrypted: %s", exc)
        return None


def _api_headers(secret_key: str, idempotency_key: str | None = None) -> dict[str, str]:
    headers = {
        "Authorization": f"Bearer {secret_key}",
        "Stripe-Version": STRIPE_API_VERSION,
        "Content-Type": "application/x-www-form-urlencoded",
    }
    if idempotency_key:
        headers["Idempotency-Key"] = idempotency_key
    return headers


def _raise_for_stripe_error(response: httpx.Response) -> None:
    """Turn a Stripe error response into a StripeError with a safe message."""
    if response.is_success:
        return
    message = "Stripe request failed"
    try:
        payload = response.json()
        message = payload.get("error", {}).get("message") or message
    except ValueError:
        pass
    # Log status only — the response body can echo request params.
    logger.error("Stripe API error (HTTP %s)", response.status_code)
    raise StripeError(message)


def pay_page_url(base_url: str, token: str) -> str:
    """The shareable link for an invoice; it outlives any one Checkout Session."""
    return f"{base_url.rstrip('/')}/pay/{token}"


def _pay_link_base_url(profile: BusinessProfile, invoice: Invoice) -> str:
    """The base URL for this invoice's pay link, or ValueError saying why it has none."""
    if invoice.document_type == "quote":
        # A quote is a proposal, not a bill; the checkout flow, PDF and email all
        # treat it that way already. Refuse here rather than collect money that
        # has no receivable to settle.
        raise ValueError("Quotes cannot have payment links. Convert the quote to an invoice first.")
    if invoice.status == "cancelled":
        # The webhook refuses payments on cancelled invoices, so the money would
        # arrive with nothing recording it.
        raise ValueError("Cancelled invoices cannot be paid online.")
    if not profile.payments_enabled:
        raise ValueError("Online payments are not enabled. Configure them in settings.")
    if (profile.payments_provider or "stripe") != "stripe":
        raise ValueError(f"Unsupported payment provider: {profile.payments_provider}")
    if invoice.amount_due <= 0:
        raise ValueError("Invoice has no outstanding balance")

    base_url = (profile.app_base_url or get_settings().app_base_url or "").rstrip("/")
    if not base_url.startswith(("https://", "http://")):
        raise ValueError(
            "Set the app base URL in settings first: the link points back to this app."
        )
    return base_url


def _is_loopback_url(url: str) -> bool:
    """Whether the URL works only on the machine the app runs on."""
    host = urlparse(url).hostname or ""
    if not host or host == "localhost" or host.endswith(".localhost"):
        return True
    try:
        address = ipaddress.ip_address(host)
    except ValueError:
        return False
    return address.is_loopback or address.is_unspecified


async def _store_pay_link(session: AsyncSession, invoice: Invoice, base_url: str) -> str:
    """Save the invoice's permanent link, keeping its token when only the base URL moved."""
    if not invoice.payment_link_id:
        invoice.payment_link_id = secrets.token_urlsafe(24)
    url = pay_page_url(base_url, invoice.payment_link_id)
    if invoice.payment_link_url != url:
        invoice.payment_link_url = url
        invoice.payment_link_created_at = utc_now()
    # Bumps updated_at when the link is new, so the next PDF render prints it.
    await session.commit()
    return url


async def ensure_payment_link(
    session: AsyncSession, profile: BusinessProfile, invoice: Invoice
) -> str | None:
    """Give an invoice about to be emailed its pay link; None when it cannot have one.

    Stripe is not called: the pay page opens a checkout when the client clicks, and
    an outage there must not stop the invoice going out. A loopback base URL is the
    unconfigured default, and a link to it would be dead in the client's inbox.
    """
    try:
        base_url = _pay_link_base_url(profile, invoice)
    except ValueError:
        return None
    if _is_loopback_url(base_url):
        return None
    return await _store_pay_link(session, invoice, base_url)


async def create_invoice_payment_link(
    session: AsyncSession, profile: BusinessProfile, invoice: Invoice
) -> str:
    """Create the pay link on request, checking with Stripe that it will work.

    Raises ValueError when the invoice cannot have a link and StripeError when
    Stripe refuses the checkout.
    """
    base_url = _pay_link_base_url(profile, invoice)
    if not invoice.payment_link_id:
        invoice.payment_link_id = secrets.token_urlsafe(24)
    # One session now so a Stripe misconfiguration shows up here, not to the client.
    await create_payment_link(profile, invoice, base_url)
    return await _store_pay_link(session, invoice, base_url)


def _checkout_email(address: str | None) -> str | None:
    """The first address in Stripe's form: it takes one and rejects a malformed value."""
    from invoice_machine.email import sanitize_recipients

    try:
        return sanitize_recipients(address or "").split(", ")[0]
    except ValueError:
        return None


async def create_payment_link(
    profile: BusinessProfile,
    invoice: Invoice,
    base_url: str,
    *,
    customer_email: str | None = None,
) -> dict:
    """Create a Stripe Checkout Session for an invoice's outstanding balance.

    Stripe returns the client to the invoice's pay page afterwards, which needs
    no login. Returns ``{"id", "url"}``. Raises StripeError on any failure.
    """
    page = pay_page_url(base_url, invoice.payment_link_id or "")
    success_url = f"{page}?result=paid"
    cancel_url = f"{page}?result=cancelled"
    secret_key = get_stripe_secret_key(profile)
    if not secret_key:
        raise StripeError("Stripe is not configured. Add an API key in settings.")

    amount_due = invoice.amount_due
    if amount_due <= 0:
        raise StripeError("Invoice has no outstanding balance to collect.")

    currency = (invoice.currency_code or "USD").lower()
    try:
        unit_amount = to_stripe_amount(amount_due, invoice.currency_code)
    except ValueError as exc:
        # Fractional yen, say. Callers report a StripeError; a ValueError is a 500.
        raise StripeError(f"This balance cannot be charged: {exc}") from exc
    doc_label = "Quote" if invoice.document_type == "quote" else "Invoice"
    product_name = f"{doc_label} {invoice.invoice_number}"

    # Form-encoded, per Stripe's API. Note there is deliberately no
    # payment_method_types field: omitting it keeps dynamic payment methods on,
    # so the accepted methods are managed from the Stripe Dashboard.
    form: dict[str, str] = {
        "mode": "payment",
        "success_url": success_url,
        "cancel_url": cancel_url,
        "client_reference_id": str(invoice.id),
        "line_items[0][quantity]": "1",
        "line_items[0][price_data][currency]": currency,
        "line_items[0][price_data][unit_amount]": str(unit_amount),
        "line_items[0][price_data][product_data][name]": product_name,
        # Echoed back on the webhook so the payment can be matched to the invoice
        # without trusting client-controlled fields.
        "metadata[invoice_id]": str(invoice.id),
        "metadata[invoice_number]": invoice.invoice_number,
        "payment_intent_data[metadata][invoice_id]": str(invoice.id),
        "integration_identifier": "invoice-machine",
    }
    if email := _checkout_email(customer_email or invoice.client_email):
        form["customer_email"] = email
    # Stripe rejects a reused idempotency key whose parameters differ, so the key
    # covers every parameter. The hour bucket bounds a replay: Stripe keeps keys
    # at least a day and sessions expire after one, so a replayed session is at
    # most an hour old, and a cached error clears within the hour.
    params_digest = hashlib.sha256(json.dumps(form, sort_keys=True).encode()).hexdigest()[:32]
    hour = int(time.time() // 3600)

    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            response = await client.post(
                f"{STRIPE_API_BASE}/checkout/sessions",
                data=form,
                headers=_api_headers(
                    secret_key, idempotency_key=f"im-invoice-{invoice.id}-{params_digest}-{hour}"
                ),
            )
    except httpx.HTTPError as exc:
        raise StripeError(f"Could not reach Stripe: {exc}") from exc

    _raise_for_stripe_error(response)
    payload = response.json()
    return {"id": payload.get("id"), "url": payload.get("url")}


async def verify_stripe_key(profile: BusinessProfile) -> dict:
    """Check the stored API key by making a trivial authenticated request."""
    secret_key = get_stripe_secret_key(profile)
    if not secret_key:
        return {"success": False, "error": "No Stripe API key is configured."}

    try:
        async with httpx.AsyncClient(timeout=_HTTP_TIMEOUT) as client:
            response = await client.get(
                f"{STRIPE_API_BASE}/checkout/sessions",
                params={"limit": 1},
                headers=_api_headers(secret_key),
            )
    except httpx.HTTPError as exc:
        return {"success": False, "error": f"Could not reach Stripe: {exc}"}

    if not response.is_success:
        try:
            message = response.json().get("error", {}).get("message", "Request rejected")
        except ValueError:
            message = "Request rejected"
        return {"success": False, "error": message}

    return {
        "success": True,
        "message": "Stripe credentials verified.",
        "mode": "live" if secret_key.startswith(("sk_live_", "rk_live_")) else "test",
    }


def verify_webhook_signature(
    payload: bytes,
    signature_header: str | None,
    webhook_secret: str,
    tolerance_seconds: int = WEBHOOK_TOLERANCE_SECONDS,
) -> dict:
    """Verify a Stripe webhook signature and return the parsed event.

    Implements Stripe's scheme: the header carries ``t=<timestamp>`` and one or
    more ``v1=<signature>`` values, where each signature is
    HMAC-SHA256("{t}.{raw_body}") keyed with the endpoint's signing secret.
    Comparison is constant-time and the timestamp is checked against a tolerance
    window so a captured request cannot be replayed indefinitely.

    Raises ValueError if the request is not a genuine, fresh Stripe event.
    """
    if not signature_header:
        raise ValueError("Missing Stripe-Signature header")
    if not webhook_secret:
        raise ValueError("No webhook signing secret is configured")

    timestamp: str | None = None
    signatures: list[str] = []
    for part in signature_header.split(","):
        key, _, value = part.strip().partition("=")
        if key == "t":
            timestamp = value
        elif key == "v1":
            signatures.append(value)

    if not timestamp or not signatures:
        raise ValueError("Malformed Stripe-Signature header")

    try:
        event_time = int(timestamp)
    except ValueError:
        raise ValueError("Malformed Stripe-Signature timestamp") from None

    if abs(time.time() - event_time) > tolerance_seconds:
        raise ValueError("Stripe webhook timestamp outside the tolerance window")

    signed_payload = timestamp.encode() + b"." + payload
    expected = hmac.new(webhook_secret.encode(), signed_payload, hashlib.sha256).hexdigest()

    if not any(hmac.compare_digest(expected, candidate) for candidate in signatures):
        raise ValueError("Stripe webhook signature verification failed")

    try:
        return json.loads(payload.decode())
    except (json.JSONDecodeError, UnicodeDecodeError):
        raise ValueError("Stripe webhook payload is not valid JSON") from None


def extract_payment_from_event(event: dict) -> dict | None:
    """Pull the invoice id and paid amount out of a completed-payment event.

    Returns None for events this app does not act on. Only the *server-side*
    metadata Stripe echoes back is trusted for the invoice id.
    """
    event_type = event.get("type")
    if event_type not in ("checkout.session.completed", "checkout.session.async_payment_succeeded"):
        return None

    session = (event.get("data") or {}).get("object") or {}

    # A completed session with an unpaid status (e.g. an async method still
    # pending) must not be recorded as money received.
    if session.get("payment_status") not in ("paid", "no_payment_required"):
        return None

    # The webhook sees every checkout on the Stripe account. This app has always
    # sent both keys; another shop's client_reference_id is just a number that can
    # match one of our invoices.
    metadata = session.get("metadata") or {}
    raw_invoice_id = metadata.get("invoice_id")
    if raw_invoice_id is None or not metadata.get("invoice_number"):
        return None
    try:
        invoice_id = int(raw_invoice_id)
    except (TypeError, ValueError):
        return None

    currency = (session.get("currency") or "usd").upper()
    amount_total = session.get("amount_total")
    if amount_total is None:
        return None

    return {
        "invoice_id": invoice_id,
        "amount": from_stripe_amount(int(amount_total), currency),
        "currency_code": currency,
        # The idempotency key. Stripe can emit two events for one checkout, so the
        # event id would let the same money be recorded twice.
        "external_id": session.get("id") or event.get("id"),
        "event_id": event.get("id"),
        "session_id": session.get("id"),
        # The event's own time, not the session's: a delayed method is paid later.
        "created": event.get("created"),
    }


def event_payment_date(created: object, profile: BusinessProfile | None) -> date:
    """The business's local date for an event's unix time; today when it is unusable.

    Not the processing time: Stripe retries for days, and a UTC date books an evening
    payment on December 31 into the next tax year.
    """
    if isinstance(created, int) and created > 0:
        try:
            return datetime.fromtimestamp(created, UTC).astimezone(business_zone(profile)).date()
        except (OverflowError, OSError, ValueError):
            pass
    return business_now(profile).date()
