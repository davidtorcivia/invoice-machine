"""Caching, compression and 404s for the built frontend."""

import gzip

import pytest
from httpx import ASGITransport, AsyncClient

from invoice_machine import main


@pytest.fixture
def built_site(monkeypatch, tmp_path):
    """A stand-in for the build output, so the tests do not depend on one existing."""
    immutable = tmp_path / "_app" / "immutable"
    immutable.mkdir(parents=True)
    (immutable / "app.abc123.js").write_text("console.log('hello');\n" * 200)
    (immutable / "font.abc123.woff2").write_bytes(b"\0" * 5000)
    (tmp_path / "index.html").write_text("<!doctype html><title>Invoices</title>")
    (tmp_path / "sw.js").write_text("self.x = 1;")
    monkeypatch.setattr(main, "STATIC_DIR", tmp_path)
    monkeypatch.setattr(main, "STATIC_DIR_RESOLVED", tmp_path.resolve())
    return tmp_path


def _browser(**headers):
    return AsyncClient(
        transport=ASGITransport(app=main.app), base_url="http://test", headers=headers
    )


@pytest.mark.asyncio
async def test_only_hashed_files_are_cached_for_good(built_site):
    async with _browser() as client:
        hashed = await client.get("/_app/immutable/app.abc123.js")
        worker = await client.get("/sw.js")
        page = await client.get("/invoices/1")

    assert hashed.headers["cache-control"] == "public, max-age=31536000, immutable"
    assert worker.headers["cache-control"] == "no-cache"
    # Otherwise a browser goes on running the old app after an upgrade.
    assert page.headers["cache-control"] == "no-cache"
    assert "<title>Invoices" in page.text


@pytest.mark.asyncio
@pytest.mark.parametrize("encoding", ["identity", "gzip"])
async def test_an_unchanged_file_is_a_304(built_site, encoding):
    async with _browser(**{"accept-encoding": encoding}) as client:
        for path in ("/", "/_app/immutable/app.abc123.js"):
            first = await client.get(path)
            again = await client.get(path, headers={"if-none-match": first.headers["etag"]})
            assert (first.status_code, again.status_code) == (200, 304)
            assert again.content == b""
            assert again.headers["cache-control"] == first.headers["cache-control"]

        (built_site / "index.html").write_text("<!doctype html><title>New release</title>")
        etag = (await client.get("/")).headers["etag"]
        assert (
            await client.get("/", headers={"if-none-match": f'"not-{etag[1:]}'})
        ).status_code == 200


@pytest.mark.asyncio
async def test_text_is_compressed_and_binary_is_not(built_site):
    async with _browser(**{"accept-encoding": "gzip"}) as client:
        async with client.stream("GET", "/_app/immutable/app.abc123.js") as script:
            raw = b"".join([chunk async for chunk in script.aiter_raw()])
        font = await client.get("/_app/immutable/font.abc123.woff2")
    async with _browser(**{"accept-encoding": "identity"}) as client:
        plain = await client.get("/_app/immutable/app.abc123.js")

    assert script.headers["content-encoding"] == "gzip"
    assert script.headers["vary"] == plain.headers["vary"] == "Accept-Encoding"
    assert "javascript" in script.headers["content-type"]
    assert len(raw) < len(plain.content)
    assert gzip.decompress(raw) == plain.content
    assert script.headers["etag"] != plain.headers["etag"]
    assert "content-encoding" not in font.headers


@pytest.mark.asyncio
async def test_missing_assets_and_api_routes_are_404(built_site, test_client):
    """The app shell with a 200 turns into a MIME type or JSON error later."""
    for path in ("/_app/immutable/gone.js", "/api/no-such-route"):
        response = await test_client.get(path)
        assert response.status_code == 404, path
        assert response.json() == {"detail": "Not found"}


@pytest.mark.asyncio
async def test_invoice_pdf_is_never_served_from_a_cache(test_client, monkeypatch, tmp_path):
    pdf = tmp_path / "x.pdf"
    pdf.write_bytes(b"%PDF-1.7")

    async def render(session, invoice):
        invoice.pdf_path = "x.pdf"
        return pdf

    monkeypatch.setattr("invoice_machine.pdf.generator.store_invoice_pdf", render)
    monkeypatch.setattr("invoice_machine.api.invoices.confined_file", lambda *a, **k: pdf)
    invoice_id = (await test_client.post("/api/invoices", json={})).json()["id"]

    response = await test_client.get(f"/api/invoices/{invoice_id}/pdf")

    assert response.status_code == 200, response.text
    assert response.headers["cache-control"] == "no-store"
