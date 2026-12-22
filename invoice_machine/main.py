"""FastAPI application entry point."""

import asyncio
import gzip
import logging
import mimetypes
import os
import sys
from functools import lru_cache
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.responses import FileResponse, JSONResponse, Response
from starlette.applications import Starlette
from starlette.routing import Route
from starlette.staticfiles import NotModifiedResponse, StaticFiles

from invoice_machine import __version__
from invoice_machine.api import (
    analytics,
    api_keys,
    auth,
    backup,
    client_links,
    clients,
    email,
    email_templates,
    export,
    invoices,
    line_history,
    mcp,
    pay,
    payment_settings,
    payments,
    profile,
    recurring,
    search,
    system,
    trash,
    webhooks,
)
from invoice_machine.app_middleware import configure_http_middleware, static_dir
from invoice_machine.app_runtime import lifespan
from invoice_machine.config import get_settings
from invoice_machine.observability import RequestIdFilter
from invoice_machine.skill_manifest import render_skill_manifest
from invoice_machine.utils import utc_now

_log_handler = logging.StreamHandler(sys.stdout)
_log_handler.addFilter(RequestIdFilter())
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s %(levelname)s %(name)s [%(request_id)s] %(message)s",
    handlers=[_log_handler],
)

settings = get_settings()
if settings.sentry_dsn:
    import sentry_sdk

    # Bodies and locals can carry SMTP, S3, and Stripe secrets on settings saves.
    sentry_sdk.init(
        dsn=settings.sentry_dsn,
        environment=settings.environment,
        release=f"invoice-machine@{__version__}",
        send_default_pii=False,
        max_request_body_size="never",
        include_local_variables=False,
    )
STATIC_DIR = static_dir()
STATIC_DIR_RESOLVED = STATIC_DIR.resolve()
_is_production = settings.environment.lower() == "production"

app = FastAPI(
    title="Invoice Machine",
    description="AI-first invoicing application",
    version=__version__,
    lifespan=lifespan,
    docs_url=None if _is_production else "/docs",
    redoc_url=None if _is_production else "/redoc",
    openapi_url=None if _is_production else "/openapi.json",
)
app.state.restore_lock = asyncio.Lock()
app.state.restore_in_progress = False
app.state.active_requests = 0
app.state.started_at = utc_now()
app.state.scheduler_active = False
app.state.jobs = {}

configure_http_middleware(app)

app.include_router(auth.router)
app.include_router(profile.router)
app.include_router(api_keys.router)
app.include_router(clients.router)
app.include_router(invoices.router)
app.include_router(client_links.router)
app.include_router(line_history.router)
app.include_router(trash.router)
app.include_router(backup.router)
app.include_router(recurring.router)
app.include_router(email.router)
app.include_router(email_templates.router)
app.include_router(search.router)
app.include_router(analytics.router)
app.include_router(payments.router)
app.include_router(payment_settings.router)
app.include_router(export.router)
app.include_router(webhooks.router)
app.include_router(pay.router)
app.include_router(system.router)

# Streamable HTTP is the primary MCP transport. It must be an exact "/mcp"
# route on the main app (not a route inside the mount below) because hitting a
# mount root triggers a 307 redirect that not all MCP clients follow.
# Route() rather than add_route(): the handler is an ASGI app, which Route
# accepts but add_route's request-response signature does not.
app.router.routes.append(
    Route("/mcp", mcp.mcp_streamable_http_handler, methods=["POST", "GET", "DELETE"])
)

mcp_asgi_app = Starlette(
    routes=[
        # Legacy SSE transport, kept for existing client configs.
        Route("/sse", endpoint=mcp.mcp_sse_handler),
        Route("/messages/", endpoint=mcp.mcp_messages_handler, methods=["POST"]),
        Route("/status", endpoint=mcp.mcp_status_handler),
    ]
)
app.mount("/mcp", mcp_asgi_app)


@app.get("/health")
async def health_check(request: Request):
    """Health check: verifies the app can reach the database.

    Skips the DB check while a backup restore is swapping the database file so
    the container isn't marked unhealthy (and restarted) mid-restore.
    """
    scheduler = "active" if getattr(request.app.state, "scheduler_active", False) else "standby"
    if getattr(request.app.state, "restore_in_progress", False):
        return {"status": "healthy", "scheduler": scheduler}

    from sqlalchemy import text

    from invoice_machine.database import async_session_maker

    try:
        async with async_session_maker() as session:
            await session.execute(text("SELECT 1"))
    except Exception:
        return JSONResponse({"status": "unhealthy", "scheduler": scheduler}, status_code=503)
    return {"status": "healthy", "scheduler": scheduler}


@app.get("/SKILL.md", include_in_schema=False)
async def skill_manifest(request: Request):
    """Serve a comprehensive skill manifest for bot integrations."""
    base_url = str(request.base_url).rstrip("/")
    content = render_skill_manifest(base_url)
    return Response(content, media_type="text/markdown")


# FileResponse sets validators but never answers 304; this knows the rules.
_conditional = StaticFiles(directory=STATIC_DIR, check_dir=False)
# Below this the gzip header costs about what compression saves.
_GZIP_MIN_BYTES = 1000


@lru_cache(maxsize=256)
def _gzipped(path: Path, mtime_ns: int) -> bytes:
    """A built asset compressed once per build; mtime_ns keys out a replaced file."""
    return gzip.compress(path.read_bytes(), mtime=0)


def _static_response(request: Request, file_path: Path) -> Response:
    """Serve a built file with validators, caching rules and compression.

    Only these files are compressed, not responses in general: PDFs and backups are
    compressed already, and the MCP streams must not be buffered.
    """
    stat = os.stat(file_path)
    response: Response = FileResponse(file_path, stat_result=stat)
    media_type = mimetypes.guess_type(file_path)[0] or ""
    is_text = media_type.startswith("text/") or media_type in (
        "application/javascript",
        "application/json",
        "image/svg+xml",
    )
    if is_text and stat.st_size >= _GZIP_MIN_BYTES:
        response.headers["Vary"] = "Accept-Encoding"
        if "gzip" in request.headers.get("accept-encoding", "").lower():
            response = Response(
                _gzipped(file_path, stat.st_mtime_ns),
                media_type=media_type,
                headers={
                    "Content-Encoding": "gzip",
                    "Vary": "Accept-Encoding",
                    "Last-Modified": response.headers["last-modified"],
                    # Different bytes, so a different strong validator.
                    "ETag": f'{response.headers["etag"][:-1]}-gzip"',
                },
            )
    # Names under _app/immutable carry a content hash. Everything else keeps its name
    # across upgrades, so without no-cache a browser goes on running the old app.
    hashed = file_path.is_relative_to(STATIC_DIR_RESOLVED / "_app" / "immutable")
    response.headers["Cache-Control"] = (
        "public, max-age=31536000, immutable" if hashed else "no-cache"
    )
    if _conditional.is_not_modified(response.headers, request.headers):
        return NotModifiedResponse(response.headers)
    return response


@app.get("/{path:path}")
def serve_spa(request: Request, path: str):
    """Serve static files or fall back to index.html for SPA routing."""
    if path:
        file_path = (STATIC_DIR / path).resolve()
        try:
            file_path.relative_to(STATIC_DIR_RESOLVED)
        except ValueError:
            return JSONResponse({"detail": "Not found"}, status_code=404)

        if file_path.is_file():
            return _static_response(request, file_path)

        # index.html in place of a missing script or API route is a 200 that
        # fails later, as a MIME type or JSON error.
        if path.split("/", 1)[0] in ("_app", "api"):
            return JSONResponse({"detail": "Not found"}, status_code=404)

    index_path = STATIC_DIR_RESOLVED / "index.html"
    if index_path.is_file():
        return _static_response(request, index_path)

    return JSONResponse({"detail": "Not found"}, status_code=404)


if __name__ == "__main__":
    import uvicorn

    uvicorn.run("invoice_machine.main:app", host="0.0.0.0", port=8080, reload=True)
