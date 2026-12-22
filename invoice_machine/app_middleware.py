"""Middleware and request guards for the FastAPI application."""

from __future__ import annotations

import base64
import hashlib
import logging
import re
import secrets
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, Request, Response, status
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import JSONResponse
from slowapi import _rate_limit_exceeded_handler
from slowapi.errors import RateLimitExceeded
from starlette.datastructures import Headers
from starlette.middleware.base import BaseHTTPMiddleware

from invoice_machine.api.auth import SESSION_COOKIE_NAME, get_session_data
from invoice_machine.config import get_settings
from invoice_machine.observability import RequestIdMiddleware
from invoice_machine.rate_limit import bearer_auth_throttle, get_client_ip, limiter

settings = get_settings()
logger = logging.getLogger(__name__)
PUBLIC_PATHS = {
    "/health",
    "/api/auth/status",
    "/api/auth/setup",
    "/api/auth/login",
    # Provider webhooks cannot carry a session cookie or a CSRF token. They are
    # authenticated by the provider's request signature inside the handler, which
    # is a stronger guarantee than either — see api/webhooks.py. CSRF is moot:
    # there is no ambient credential for a browser to be tricked into replaying.
    "/api/webhooks/stripe",
}
UNSAFE_METHODS = {"POST", "PUT", "PATCH", "DELETE"}


def static_dir() -> Path:
    """Directory holding the built SPA, relative to the working directory."""
    return Path("invoice_machine/static")


@lru_cache(maxsize=1)
def spa_inline_script_hashes() -> tuple[str, ...]:
    """CSP source hashes for the inline scripts in the built SPA shell.

    SvelteKit emits one inline <script> in index.html to boot hydration. Under a
    strict ``script-src 'self'`` the browser refuses to run it and the whole app
    is a blank page. Hashing it keeps the policy strict while letting exactly
    that script through.

    Cached because it is per-build, not per-request. Empty when the SPA has not
    been built (running the API alone in development).
    """
    index_path = static_dir() / "index.html"
    try:
        html = index_path.read_text(encoding="utf-8")
    except OSError:
        return ()

    hashes = []
    for body in re.findall(r"<script(?![^>]*\bsrc=)[^>]*>(.*?)</script>", html, re.S):
        digest = hashlib.sha256(body.encode("utf-8")).digest()
        hashes.append(f"'sha256-{base64.b64encode(digest).decode('ascii')}'")

    if not hashes:
        logger.debug("No inline scripts found in %s", index_path)
    return tuple(hashes)


def build_spa_csp_policy(request: Request) -> str:
    """Build the SPA CSP policy, with Cloudflare allowances when applicable."""
    # Hashes rather than 'unsafe-inline': a hash admits exactly the script we
    # shipped, while 'unsafe-inline' would admit any script an XSS could inject.
    script_src = ["'self'", *spa_inline_script_hashes()]
    connect_src = ["'self'"]

    if request.headers.get("cf-ray") or request.headers.get("cf-visitor"):
        # Cloudflare Insights loads from its own origin with a src attribute, so
        # allowing the host is enough; it needs no inline permission.
        script_src.append("https://static.cloudflareinsights.com")
        connect_src.extend(
            [
                "https://cloudflareinsights.com",
                "https://*.cloudflareinsights.com",
                "https://static.cloudflareinsights.com",
            ]
        )

    policy = (
        "default-src 'self'; "
        "base-uri 'self'; "
        "object-src 'none'; "
        "frame-ancestors 'none'; "
        "form-action 'self'; "
        "img-src 'self' data: blob:; "
        "font-src 'self' https://fonts.gstatic.com; "
        "style-src 'self' 'unsafe-inline' https://fonts.googleapis.com; "
        f"script-src {' '.join(script_src)}; "
        "script-src-attr 'none'; "
        f"connect-src {' '.join(connect_src)}; "
        "worker-src 'self'; "
        "manifest-src 'self'"
    )
    if settings.environment.lower() == "production":
        policy += "; upgrade-insecure-requests"
    return policy


class RequestSizeExceeded(Exception):
    """Raised when a request body exceeds the configured limit."""


class RequestSizeLimitMiddleware:
    """Limit request body size to prevent DoS attacks."""

    def __init__(self, app, max_body_size: int = 10 * 1024 * 1024):
        self.app = app
        self.max_body_size = max_body_size

    async def __call__(self, scope, receive, send):
        if scope.get("type") != "http":
            await self.app(scope, receive, send)
            return

        headers = Headers(scope=scope)
        content_length = headers.get("content-length")
        if content_length:
            try:
                if int(content_length) > self.max_body_size:
                    response = JSONResponse({"detail": "Request body too large"}, status_code=413)
                    await response(scope, receive, send)
                    return
            except ValueError:
                pass

        received = 0

        async def limited_receive():
            nonlocal received
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body", b""))
                if received > self.max_body_size:
                    raise RequestSizeExceeded()
            return message

        try:
            await self.app(scope, limited_receive, send)
        except RequestSizeExceeded:
            response = JSONResponse({"detail": "Request body too large"}, status_code=413)
            await response(scope, receive, send)


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Add security headers to all responses."""

    async def dispatch(self, request: Request, call_next):
        response: Response = await call_next(request)
        response.headers["X-Frame-Options"] = "DENY"
        response.headers["X-Content-Type-Options"] = "nosniff"
        # Defaults: the client page sends stricter values of its own for both.
        response.headers.setdefault("Referrer-Policy", "strict-origin-when-cross-origin")
        response.headers["Permissions-Policy"] = (
            "geolocation=(), microphone=(), camera=(), payment=()"
        )
        response.headers.setdefault(
            "Content-Security-Policy",
            "default-src 'none'; frame-ancestors 'none'"
            if request.url.path.startswith("/api/")
            else build_spa_csp_policy(request),
        )
        return response


def _extract_bearer_token(request: Request) -> str | None:
    """Extract bearer token from the Authorization header."""
    auth_header = request.headers.get("Authorization", "")
    if not auth_header.startswith("Bearer "):
        return None
    token = auth_header[7:].strip()
    return token or None


async def _verify_bot_api_key(token: str | None) -> bool:
    """Verify bot API key for bearer-token authentication."""
    if not token:
        return False

    from invoice_machine.api_keys import authenticate_api_key

    return await authenticate_api_key("bot", token)


def _warn_production_misconfig() -> None:
    """Log the production settings that silently break the app in a browser."""
    if settings.environment.lower() != "production":
        return
    # The app's own origin missing from the CORS allow-list is a common
    # misconfiguration (e.g. the invoice/invoices typo).
    origins = settings.cors_origins_list
    base = settings.app_base_url.rstrip("/")
    if base and base not in origins:
        logger.warning(
            "CORS_ORIGINS (%s) does not include APP_BASE_URL (%s); "
            "cross-origin browser requests from the app will be blocked.",
            origins,
            base,
        )
    if not settings.secure_cookies:
        logger.warning(
            "SECURE_COOKIES is off in production; the session cookie will be "
            "sent over plain HTTP. Set SECURE_COOKIES=true behind HTTPS."
        )


async def _auth_middleware(request: Request, call_next):
    """Require a bot bearer key or a web session (plus CSRF on writes) under /api/."""
    path = request.url.path

    if path in PUBLIC_PATHS or not path.startswith("/api/"):
        return await call_next(request)

    if request.method == "OPTIONS":
        return await call_next(request)

    # Key management, backups and payment settings are web-session-only: a
    # bot key must not mint or revoke keys, a restore (or a download-edit-
    # restore cycle) would resurrect revoked keys and forge sessions, and
    # swapping the Stripe keys would route payments to another account.
    # Bearer auth is skipped there and cookie auth applies.
    if not path.startswith(
        ("/api/auth/", "/api/api-keys", "/api/backups", "/api/settings/payments")
    ):
        bearer_token = _extract_bearer_token(request)
        if bearer_token:
            client_ip = get_client_ip(request)
            if bearer_auth_throttle.is_blocked(client_ip):
                return JSONResponse(
                    {"detail": "Too many authentication attempts. Try again later."},
                    status_code=status.HTTP_429_TOO_MANY_REQUESTS,
                )
            if await _verify_bot_api_key(bearer_token):
                return await call_next(request)
            # Invalid bearer token: count it before falling back to cookie auth.
            bearer_auth_throttle.record_failure(client_ip)

    session_token = request.cookies.get(SESSION_COOKIE_NAME)
    if not session_token:
        return JSONResponse(
            {"detail": "Authentication required"},
            status_code=status.HTTP_401_UNAUTHORIZED,
        )

    # Imported per request: tests swap the module attribute for a temp database.
    from invoice_machine.database import async_session_maker

    async with async_session_maker() as db_session:
        user_session = await get_session_data(db_session, session_token)
        if not user_session or not user_session.user_id:
            return JSONResponse(
                {"detail": "Session expired"},
                status_code=status.HTTP_401_UNAUTHORIZED,
            )

        if request.method in UNSAFE_METHODS:
            csrf_header = request.headers.get("X-CSRF-Token")
            if not csrf_header or not secrets.compare_digest(user_session.csrf_token, csrf_header):
                return JSONResponse(
                    {"detail": "Invalid CSRF token"},
                    status_code=status.HTTP_403_FORBIDDEN,
                )

    return await call_next(request)


def configure_http_middleware(app: FastAPI) -> None:
    """Attach shared middleware and request guards to the app."""
    _warn_production_misconfig()

    app.state.limiter = limiter
    # slowapi's handler is typed for RateLimitExceeded; Starlette types every
    # handler's second parameter as Exception, so the narrower one never fits.
    app.add_exception_handler(RateLimitExceeded, _rate_limit_exceeded_handler)  # pyright: ignore[reportArgumentType]
    app.add_middleware(
        CORSMiddleware,
        allow_origins=settings.cors_origins_list,
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE"],
        allow_headers=[
            "Content-Type",
            "Authorization",
            "Accept",
            "X-Requested-With",
            "X-CSRF-Token",
        ],
    )
    app.add_middleware(SecurityHeadersMiddleware)
    app.add_middleware(RequestSizeLimitMiddleware)
    app.middleware("http")(_auth_middleware)

    # Registered last so it sits OUTSIDE _auth_middleware: a request must be turned
    # away (503) during a restore before _auth_middleware can open a DB connection
    # mid-swap, and active_requests must count every in-flight request (including
    # those still in auth) so the restore drain can actually see them.
    @app.middleware("http")
    async def restore_guard_middleware(request: Request, call_next):
        app_state = app.state

        if getattr(app_state, "restore_in_progress", False) and request.url.path != "/health":
            return JSONResponse(
                {"detail": "Service temporarily unavailable during backup restore"},
                status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            )

        app_state.active_requests = getattr(app_state, "active_requests", 0) + 1
        try:
            return await call_next(request)
        finally:
            app_state.active_requests = max(0, getattr(app_state, "active_requests", 0) - 1)

    # Outermost so the id covers auth rejections and the restore guard too.
    app.add_middleware(RequestIdMiddleware)
