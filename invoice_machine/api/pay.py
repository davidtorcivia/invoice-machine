"""The public page behind every client link: /pay/<token>.

No login: the unguessable token in the path is the credential. It shows one document,
starts a Stripe checkout for its balance, or takes one answer to a quote. Everything is
under /pay/ because people behind a login wall already let that path through.
"""

import logging
from functools import lru_cache
from pathlib import Path

from fastapi import APIRouter, Depends, Form, Request
from fastapi.responses import FileResponse, HTMLResponse, RedirectResponse, Response
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.background import BackgroundTask

from invoice_machine.api.auth import SESSION_COOKIE_NAME, get_session_data
from invoice_machine.app_middleware import static_dir
from invoice_machine.config import get_settings
from invoice_machine.database import BusinessProfile, Invoice, get_session
from invoice_machine.rate_limit import limiter
from invoice_machine.service.client_page import (
    find_document,
    is_issued,
    note_link_opened,
    render_document,
    render_message,
    sender_name,
)
from invoice_machine.service.common import takes_online_payment
from invoice_machine.service.email import invoice_recipient
from invoice_machine.service.quote_responses import (
    ACCEPTED,
    DECLINED,
    notify_owner,
    record_response,
)
from invoice_machine.service.stripe_links import StripeError, create_payment_link
from invoice_machine.utils import confined_file, sanitize_filename_component

logger = logging.getLogger(__name__)

router = APIRouter(include_in_schema=False)

# The token is in the URL, so it must not leak through a cache, a referrer or a search
# engine. no-transform also stops Cloudflare from hiding email addresses behind a script,
# which this page's policy blocks: the client would read "[email protected]".
_PRIVATE_HEADERS = {
    "Cache-Control": "no-store, no-transform",
    "Referrer-Policy": "no-referrer",
    "X-Robots-Tag": "noindex, nofollow",
}
# Tighter than the app's own policy: the page has no scripts, so none may run.
_PAGE_HEADERS = _PRIVATE_HEADERS | {
    "Content-Security-Policy": (
        "default-src 'none'; img-src data:; font-src 'self'; style-src 'unsafe-inline'; "
        "form-action 'self'; base-uri 'none'; frame-ancestors 'none'"
    )
}


def _page(html: str, status_code: int = 200) -> HTMLResponse:
    return HTMLResponse(html, status_code=status_code, headers=_PAGE_HEADERS)


def _back_to_page(token: str, result: str | None = None, **kwargs) -> RedirectResponse:
    """Redirect to the page, so that reloading it never repeats a POST."""
    query = f"?result={result}" if result else ""
    return RedirectResponse(
        f"/pay/{token}{query}", status_code=303, headers=_PRIVATE_HEADERS, **kwargs
    )


def _not_found() -> HTMLResponse:
    """The same for a mistyped, replaced or trashed link: it must not say which."""
    return _page(
        render_message(
            "Link not found",
            "This link does not work. It may have been replaced, or cut short in an email. "
            "Please ask whoever sent it to you for a new one.",
        ),
        status_code=404,
    )


async def _open(session: AsyncSession, token: str) -> Invoice | Response:
    """The document a client may see, or the page that says why there is none."""
    document = await find_document(session, token)
    if document is None:
        return _not_found()
    if not is_issued(document):
        sender = sender_name(await BusinessProfile.get_or_create(session))
        message = f"{sender} has not sent this document yet. Please check back later."
        return _page(render_message("Not available yet", message), status_code=404)
    return document


@lru_cache(maxsize=2)
def _font_file(subset: str) -> Path | None:
    """The app's own Inter, which the build stores under a hashed name."""
    assets = static_dir() / "_app" / "immutable" / "assets"
    return next(iter(assets.glob(f"inter-{subset}-wght-normal.*.woff2")), None)


# Under /pay/ because a login wall in front of the app covers /_app/.
@router.get("/pay/inter-{subset}.woff2")
def pay_font(subset: str) -> Response:
    """The PDF's typeface, for the page."""
    font = _font_file(subset) if subset in ("latin", "latin-ext") else None
    if font is None:
        return Response(status_code=404)
    return FileResponse(
        font, media_type="font/woff2", headers={"Cache-Control": "public, max-age=604800"}
    )


@router.get("/pay/{token}")
@limiter.limit("60/minute")
async def client_page(
    request: Request,
    token: str,
    result: str | None = None,
    session: AsyncSession = Depends(get_session),
):
    """Show the client their invoice or quote."""
    document = await _open(session, token)
    if isinstance(document, Response):
        return document
    html = await render_document(session, document, result=result)

    cookie = request.cookies.get(SESSION_COOKIE_NAME)
    if not cookie or not await get_session_data(session, cookie):
        # Not the owner checking their own link.
        await note_link_opened(session, document)
    return _page(html)


@router.get("/pay/{token}/pdf")
@limiter.limit("20/minute")
async def client_pdf(request: Request, token: str, session: AsyncSession = Depends(get_session)):
    """Download the document's PDF."""
    from invoice_machine.pdf.generator import store_invoice_pdf

    document = await _open(session, token)
    if isinstance(document, Response):
        return document
    stored = await store_invoice_pdf(session, document)
    pdf = confined_file(get_settings().pdf_dir, Path(stored).name)
    if pdf is None or not pdf.is_file():
        return _not_found()
    name = sanitize_filename_component(document.invoice_number, document.document_type)
    return FileResponse(
        pdf, media_type="application/pdf", filename=f"{name}.pdf", headers=_PRIVATE_HEADERS
    )


@router.get("/pay/{token}/checkout")
@limiter.limit("30/minute")
async def client_checkout(
    request: Request, token: str, session: AsyncSession = Depends(get_session)
):
    """Send the client to a fresh Stripe checkout for what is still owed."""
    invoice = await _open(session, token)
    if isinstance(invoice, Response):
        return invoice
    profile = await BusinessProfile.get_or_create(session)
    base_url = profile.app_base_url or get_settings().app_base_url or ""
    if not takes_online_payment(profile, invoice) or not base_url:
        # Paid, cancelled or switched off since the page was opened. The page says which.
        return _back_to_page(token)
    try:
        link = await create_payment_link(
            profile,
            invoice,
            base_url,
            customer_email=await invoice_recipient(session, invoice),
        )
    except StripeError:
        logger.warning("Client page could not start a checkout for invoice %s", invoice.id)
        return _page(await render_document(session, invoice, result="unavailable"), status_code=503)
    return RedirectResponse(link["url"], status_code=303, headers=_PRIVATE_HEADERS)


async def _answer(
    session: AsyncSession,
    token: str,
    response: str,
    terms: str,
    *,
    name: str | None = None,
    reason: str | None = None,
) -> Response:
    quote = await _open(session, token)
    if isinstance(quote, Response):
        return quote
    if quote.document_type != "quote":
        return _back_to_page(token)
    quote_id = quote.id
    outcome = await record_response(session, quote, response, terms, name=name, reason=reason)
    if outcome != "recorded":
        return _back_to_page(token, "changed" if outcome == "changed" else None)
    # After the response has gone out: a slow mail server is not the client's problem.
    notify = BackgroundTask(notify_owner, quote_id, response, name=name, reason=reason)
    return _back_to_page(token, "answered", background=notify)


# POST only. Mail scanners and link previews follow every GET, and one of those must
# never be able to accept a quote.
@router.post("/pay/{token}/accept")
@limiter.limit("10/minute")
async def accept_quote(
    request: Request,
    token: str,
    name: str = Form("", max_length=255),
    terms: str = Form("", max_length=64),
    session: AsyncSession = Depends(get_session),
):
    """Accept a quote in the client's name."""
    # One line of printable text: it goes into an email subject.
    name = " ".join("".join(c if c.isprintable() else " " for c in name).split())
    if not name:
        document = await _open(session, token)
        return document if isinstance(document, Response) else _back_to_page(token, "name")
    return await _answer(session, token, ACCEPTED, terms, name=name)


@router.post("/pay/{token}/decline")
@limiter.limit("10/minute")
async def decline_quote(
    request: Request,
    token: str,
    # The field allows 1000; line breaks arrive as two characters each.
    reason: str = Form("", max_length=2000),
    terms: str = Form("", max_length=64),
    session: AsyncSession = Depends(get_session),
):
    """Decline a quote, with a reason if the client gives one."""
    return await _answer(session, token, DECLINED, terms, reason=reason.strip() or None)


@router.get("/pay/{path:path}")
def unknown_page(path: str) -> HTMLResponse:
    """Keep the app's login screen from answering for a damaged link."""
    return _not_found()
