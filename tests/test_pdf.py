"""Tests for PDF generation functionality."""

import base64
import tempfile
from datetime import UTC, date, datetime
from decimal import Decimal
from pathlib import Path
from unittest.mock import AsyncMock, MagicMock, patch

import pytest

from invoice_machine.database import BusinessProfile, Invoice, InvoiceItem
from invoice_machine.utils import utc_now

try:
    from weasyprint import HTML
    from weasyprint.formatting_structure.boxes import TextBox

    from invoice_machine.pdf.generator import (
        _generate_pdf_sync,
        generate_pdf,
        get_logo_data_uri,
        render_invoice_html,
        strftime_filter,
        zfill_filter,
    )
except OSError as e:
    pytest.skip(
        f"WeasyPrint dependencies missing: {e}",
        allow_module_level=True,
    )


class TestFilters:
    """Tests for Jinja2 template filters."""

    def test_strftime_filter_date(self):
        test_date = date(2025, 1, 15)
        assert strftime_filter(test_date, "%m/%d/%y") == "01/15/25"
        assert strftime_filter(test_date, "%B %d, %Y") == "January 15, 2025"

    def test_strftime_filter_none(self):
        assert strftime_filter(None) == ""

    def test_strftime_filter_string(self):
        assert strftime_filter("2025-01-15") == "2025-01-15"

    def test_zfill_filter(self):
        assert zfill_filter(5, 3) == "005"
        assert zfill_filter(123, 5) == "00123"
        assert zfill_filter("42", 4) == "0042"


class TestGetLogoBase64:
    """Tests for logo loading and path traversal protection."""

    def test_get_logo_data_uri_no_path(self):
        profile = MagicMock(spec=BusinessProfile)
        profile.logo_path = None
        assert get_logo_data_uri(profile) is None

    def test_get_logo_data_uri_path_traversal_slash(self):
        profile = MagicMock(spec=BusinessProfile)
        profile.logo_path = "../etc/passwd"
        assert get_logo_data_uri(profile) is None

    def test_get_logo_data_uri_path_traversal_backslash(self):
        profile = MagicMock(spec=BusinessProfile)
        profile.logo_path = "..\\windows\\system.ini"
        assert get_logo_data_uri(profile) is None

    def test_get_logo_data_uri_path_traversal_dotdot(self):
        profile = MagicMock(spec=BusinessProfile)
        profile.logo_path = "..logo.png"
        assert get_logo_data_uri(profile) is None

    def test_get_logo_data_uri_nonexistent(self):
        profile = MagicMock(spec=BusinessProfile)
        profile.logo_path = "nonexistent.png"

        with patch("invoice_machine.pdf.generator.settings") as mock_settings:
            mock_settings.logo_dir = Path(tempfile.gettempdir())
            assert get_logo_data_uri(profile) is None

    def test_get_logo_data_uri_valid_file(self):
        profile = MagicMock(spec=BusinessProfile)
        profile.logo_path = "test_logo.png"

        with tempfile.TemporaryDirectory() as tmpdir:
            logo_dir = Path(tmpdir)
            logo_file = logo_dir / "test_logo.png"
            logo_file.write_bytes(b"PNG fake image data")

            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.logo_dir = logo_dir
                result = get_logo_data_uri(profile)

                assert result is not None
                # A complete data: URI, with the payload still valid base64.
                assert result.startswith("data:")
                decoded = base64.b64decode(result.split(",", 1)[1])
                assert decoded == b"PNG fake image data"


class TestGeneratePDF:
    """Tests for PDF generation."""

    @pytest.fixture
    def mock_invoice(self):
        """Create a mock invoice for testing."""
        invoice = MagicMock(spec=Invoice)
        invoice.id = 1
        invoice.invoice_number = "20250115-1"
        invoice.document_type = "invoice"
        invoice.client_name = "Test Client"
        invoice.client_business = "Test Corp"
        invoice.client_email = "test@example.com"
        invoice.issue_date = date(2025, 1, 15)
        invoice.due_date = date(2025, 2, 15)
        invoice.subtotal = Decimal("1000.00")
        invoice.total = Decimal("1000.00")
        invoice.currency_code = "USD"
        invoice.status = "draft"
        invoice.notes = "Test notes"
        invoice.tax_enabled = 0
        invoice.tax_rate = Decimal("0.00")
        invoice.tax_amount = Decimal("0.00")
        invoice.tax_name = "Tax"
        invoice.show_payment_instructions = True
        invoice.selected_payment_methods = None
        # Payment state, as every real invoice has.
        invoice.amount_paid = Decimal("0.00")
        invoice.amount_due = Decimal("1000.00")
        invoice.payment_link_url = None
        return invoice

    @pytest.fixture
    def mock_business_profile(self):
        """Create a mock business profile for testing."""
        profile = MagicMock(spec=BusinessProfile)
        profile.name = "Test Business"
        profile.business_name = "Test LLC"
        profile.address_line1 = "123 Test St"
        profile.city = "Test City"
        profile.state = "TS"
        profile.postal_code = "12345"
        profile.country = "United States"
        profile.email = "business@example.com"
        profile.phone = "555-1234"
        profile.logo_path = None
        profile.accent_color = "#0891b2"
        profile.default_payment_instructions = "Pay to Bank Account 12345"
        profile.payment_methods = None
        return profile

    @pytest.mark.asyncio
    async def test_generate_pdf_creates_file(self, mock_invoice, mock_business_profile, db_session):
        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_dir = Path(tmpdir)

            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir
                mock_settings.logo_dir = pdf_dir

                with patch(
                    "invoice_machine.pdf.generator.BusinessProfile.get_or_create",
                    new_callable=AsyncMock,
                    return_value=mock_business_profile,
                ):
                    with patch(
                        "invoice_machine.pdf.generator.run_in_threadpool",
                        side_effect=lambda fn, *args: fn(*args),
                    ):
                        mock_result = MagicMock()
                        mock_result.scalars.return_value.all.return_value = []
                        db_session.execute = AsyncMock(return_value=mock_result)

                        result = await generate_pdf(db_session, mock_invoice)

                        assert result == "pdfs/20250115-1-1.pdf"
                        assert (pdf_dir / "20250115-1-1.pdf").exists()

    @pytest.mark.asyncio
    async def test_generate_pdf_with_items(self, mock_invoice, mock_business_profile, db_session):
        mock_items = [
            MagicMock(
                spec=InvoiceItem,
                description="Web Development",
                quantity=10,
                unit_type="hours",
                unit_price=Decimal("100.00"),
                total=Decimal("1000.00"),
            )
        ]

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_dir = Path(tmpdir)

            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir
                mock_settings.logo_dir = pdf_dir

                with patch(
                    "invoice_machine.pdf.generator.BusinessProfile.get_or_create",
                    new_callable=AsyncMock,
                    return_value=mock_business_profile,
                ):
                    with patch(
                        "invoice_machine.pdf.generator.run_in_threadpool",
                        side_effect=lambda fn, *args: fn(*args),
                    ):
                        mock_result = MagicMock()
                        mock_result.scalars.return_value.all.return_value = mock_items
                        db_session.execute = AsyncMock(return_value=mock_result)

                        result = await generate_pdf(db_session, mock_invoice)

                        assert result == "pdfs/20250115-1-1.pdf"
                        pdf_file = pdf_dir / "20250115-1-1.pdf"
                        assert pdf_file.exists()
                        assert pdf_file.stat().st_size > 0

    @pytest.mark.asyncio
    async def test_generate_pdf_with_tax(self, mock_invoice, mock_business_profile, db_session):
        mock_invoice.tax_enabled = 1
        mock_invoice.tax_rate = Decimal("8.25")
        mock_invoice.tax_amount = Decimal("82.50")
        mock_invoice.tax_name = "Sales Tax"
        mock_invoice.total = Decimal("1082.50")

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_dir = Path(tmpdir)

            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir
                mock_settings.logo_dir = pdf_dir

                with patch(
                    "invoice_machine.pdf.generator.BusinessProfile.get_or_create",
                    new_callable=AsyncMock,
                    return_value=mock_business_profile,
                ):
                    with patch(
                        "invoice_machine.pdf.generator.run_in_threadpool",
                        side_effect=lambda fn, *args: fn(*args),
                    ):
                        mock_result = MagicMock()
                        mock_result.scalars.return_value.all.return_value = []
                        db_session.execute = AsyncMock(return_value=mock_result)

                        result = await generate_pdf(db_session, mock_invoice)

                        assert result == "pdfs/20250115-1-1.pdf"

    @pytest.mark.asyncio
    async def test_generate_pdf_quote(self, mock_invoice, mock_business_profile, db_session):
        mock_invoice.document_type = "quote"
        mock_invoice.invoice_number = "Q-20250115-1"

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_dir = Path(tmpdir)

            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir
                mock_settings.logo_dir = pdf_dir

                with patch(
                    "invoice_machine.pdf.generator.BusinessProfile.get_or_create",
                    new_callable=AsyncMock,
                    return_value=mock_business_profile,
                ):
                    with patch(
                        "invoice_machine.pdf.generator.run_in_threadpool",
                        side_effect=lambda fn, *args: fn(*args),
                    ):
                        mock_result = MagicMock()
                        mock_result.scalars.return_value.all.return_value = []
                        db_session.execute = AsyncMock(return_value=mock_result)

                        result = await generate_pdf(db_session, mock_invoice)

                        assert result == "pdfs/Q-20250115-1-1.pdf"

    @pytest.mark.asyncio
    async def test_generate_pdf_with_payment_methods(
        self, mock_invoice, mock_business_profile, db_session
    ):
        mock_invoice.selected_payment_methods = '["pm-1", "pm-2"]'
        mock_business_profile.payment_methods = (
            '[{"id": "pm-1", "name": "Bank Transfer", "instructions": "Account: 12345"}, '
            '{"id": "pm-2", "name": "Venmo", "instructions": "@mybusiness"}]'
        )

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_dir = Path(tmpdir)

            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir
                mock_settings.logo_dir = pdf_dir

                with patch(
                    "invoice_machine.pdf.generator.BusinessProfile.get_or_create",
                    new_callable=AsyncMock,
                    return_value=mock_business_profile,
                ):
                    with patch(
                        "invoice_machine.pdf.generator.run_in_threadpool",
                        side_effect=lambda fn, *args: fn(*args),
                    ):
                        mock_result = MagicMock()
                        mock_result.scalars.return_value.all.return_value = []
                        db_session.execute = AsyncMock(return_value=mock_result)

                        result = await generate_pdf(db_session, mock_invoice)

                        assert result == "pdfs/20250115-1-1.pdf"

    @pytest.mark.asyncio
    async def test_generate_pdf_long_invoice_number(
        self, mock_invoice, mock_business_profile, db_session
    ):
        mock_invoice.invoice_number = "INV-20250115-SPECIAL-CLIENT-12345"

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_dir = Path(tmpdir)

            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir
                mock_settings.logo_dir = pdf_dir

                with patch(
                    "invoice_machine.pdf.generator.BusinessProfile.get_or_create",
                    new_callable=AsyncMock,
                    return_value=mock_business_profile,
                ):
                    with patch(
                        "invoice_machine.pdf.generator.run_in_threadpool",
                        side_effect=lambda fn, *args: fn(*args),
                    ):
                        mock_result = MagicMock()
                        mock_result.scalars.return_value.all.return_value = []
                        db_session.execute = AsyncMock(return_value=mock_result)

                        result = await generate_pdf(db_session, mock_invoice)

                        assert "INV-20250115-SPECIAL-CLIENT-12345-1.pdf" in result


class TestPDFTemplate:
    """Tests for PDF template rendering."""

    def test_template_exists(self):
        template_path = Path(__file__).parent.parent / "invoice_machine" / "pdf" / "template.html"
        assert template_path.exists(), "PDF template file should exist"

    def test_template_has_required_elements(self):
        template_path = Path(__file__).parent.parent / "invoice_machine" / "pdf" / "template.html"
        content = template_path.read_text()

        assert "{{ invoice.invoice_number }}" in content or "invoice_number" in content
        assert "{{ business.name }}" in content or "business.name" in content
        assert "format_money" in content


@pytest.fixture
def fake_renderer(monkeypatch, tmp_path):
    """Replace WeasyPrint with a stub that writes an empty file into a temp pdf_dir."""
    from types import SimpleNamespace

    renders = []

    async def fake_generate(session, invoice):
        renders.append(invoice.id)
        (tmp_path / "fake.pdf").write_bytes(b"%PDF-1.4")
        return "pdfs/fake.pdf"

    monkeypatch.setattr("invoice_machine.pdf.generator.settings", SimpleNamespace(pdf_dir=tmp_path))
    monkeypatch.setattr("invoice_machine.pdf.generator.generate_pdf", fake_generate)
    return SimpleNamespace(renders=renders, file=tmp_path / "fake.pdf")


class TestStoreInvoicePDF:
    """Regression tests for PDF freshness bookkeeping and filename uniqueness."""

    @pytest.mark.asyncio
    async def test_stamping_does_not_leave_invoice_permanently_stale(
        self, db_session, invoice_with_client, business_profile, fake_renderer
    ):
        """A stamped PDF must not immediately look stale again.

        `updated_at` has an `onupdate` default that fires at flush time, always
        after the `pdf_generated_at` written in the same statement.
        """
        from invoice_machine.pdf.generator import store_invoice_pdf

        await store_invoice_pdf(db_session, invoice_with_client)
        assert fake_renderer.renders == [invoice_with_client.id]

        # Second and third fetches must reuse the stored PDF.
        await store_invoice_pdf(db_session, invoice_with_client)
        await store_invoice_pdf(db_session, invoice_with_client)
        assert fake_renderer.renders == [invoice_with_client.id]

        assert not invoice_with_client.needs_pdf_regeneration

    @pytest.mark.asyncio
    async def test_real_edit_still_invalidates_the_pdf(
        self, db_session, invoice_with_client, business_profile, fake_renderer
    ):
        """Editing the invoice must still force a re-render."""
        from invoice_machine.pdf.generator import store_invoice_pdf

        await store_invoice_pdf(db_session, invoice_with_client)

        invoice_with_client.notes = "edited"
        await db_session.commit()
        await db_session.refresh(invoice_with_client)

        await store_invoice_pdf(db_session, invoice_with_client)

        assert len(fake_renderer.renders) == 2

    @pytest.mark.asyncio
    async def test_force_always_rerenders(
        self, db_session, invoice_with_client, business_profile, fake_renderer
    ):
        """The explicit regenerate action bypasses the freshness check."""
        from invoice_machine.pdf.generator import store_invoice_pdf

        await store_invoice_pdf(db_session, invoice_with_client)
        await store_invoice_pdf(db_session, invoice_with_client, force=True)

        assert len(fake_renderer.renders) == 2

    @pytest.mark.asyncio
    async def test_missing_file_is_rerendered(
        self, db_session, invoice_with_client, business_profile, fake_renderer
    ):
        """A fresh stamp with no file on disk (e.g. after a restore) must re-render."""
        from invoice_machine.pdf.generator import store_invoice_pdf

        await store_invoice_pdf(db_session, invoice_with_client)
        fake_renderer.file.unlink()

        await store_invoice_pdf(db_session, invoice_with_client)

        assert len(fake_renderer.renders) == 2
        assert fake_renderer.file.exists()

    @pytest.mark.asyncio
    async def test_text_only_item_edit_invalidates_the_pdf(
        self, db_session, invoice_with_items, business_profile, fake_renderer
    ):
        """An item edit that leaves the totals alone still changes the document."""
        from invoice_machine.pdf.generator import store_invoice_pdf
        from invoice_machine.service.invoices import InvoiceService

        await store_invoice_pdf(db_session, invoice_with_items)
        item_id = invoice_with_items.items[0].id

        await InvoiceService.update_item(db_session, item_id, description="Typo fixed")
        await db_session.refresh(invoice_with_items)

        assert invoice_with_items.needs_pdf_regeneration
        await store_invoice_pdf(db_session, invoice_with_items)
        await store_invoice_pdf(db_session, invoice_with_items)
        assert len(fake_renderer.renders) == 2

    @pytest.mark.asyncio
    async def test_profile_change_invalidates_the_pdf(
        self, db_session, invoice_with_client, business_profile, fake_renderer
    ):
        """New bank details must reach the next download or email, once."""
        from invoice_machine.pdf.generator import store_invoice_pdf

        await store_invoice_pdf(db_session, invoice_with_client)

        business_profile.default_payment_instructions = "Wire to the new bank"
        await db_session.commit()

        await store_invoice_pdf(db_session, invoice_with_client)
        await store_invoice_pdf(db_session, invoice_with_client)
        assert len(fake_renderer.renders) == 2

    @pytest.mark.asyncio
    @pytest.mark.parametrize("model", [Invoice, BusinessProfile])
    async def test_edit_during_the_render_leaves_the_pdf_stale(
        self,
        model,
        db_session,
        session_maker,
        invoice_with_client,
        business_profile,
        fake_renderer,
        monkeypatch,
    ):
        """The PDF shows the old values, so it must not be stamped as newer than the edit."""
        from sqlalchemy import update

        from invoice_machine.pdf import generator

        fake_generate = generator.generate_pdf

        async def edited_while_rendering(session, invoice):
            async with session_maker() as other:
                await other.execute(update(model).values(updated_at=utc_now()))
                await other.commit()
            return await fake_generate(session, invoice)

        monkeypatch.setattr(generator, "generate_pdf", edited_while_rendering)
        await generator.store_invoice_pdf(db_session, invoice_with_client)

        monkeypatch.setattr(generator, "generate_pdf", fake_generate)
        async with session_maker() as fresh:
            invoice = await fresh.get(Invoice, invoice_with_client.id)
            await generator.store_invoice_pdf(fresh, invoice)
        assert len(fake_renderer.renders) == 2

    def test_filenames_are_unique_across_punctuation_variants(self):
        """ "INV.001" and "INV001" must not share a PDF file.

        sanitize_filename_component drops dots, so the filename cannot be built
        from the invoice number alone.
        """
        from invoice_machine.pdf.generator import invoice_pdf_filename

        first = Invoice(id=1, invoice_number="INV.001", issue_date=date(2026, 1, 15))
        second = Invoice(id=2, invoice_number="INV001", issue_date=date(2026, 1, 15))

        assert invoice_pdf_filename(first) != invoice_pdf_filename(second)


class TestLogoDataUri:
    """The data: URI must describe the logo's real format, not always PNG."""

    def _profile_with_logo(self, logo_dir: Path, name: str, content: bytes) -> BusinessProfile:
        (logo_dir / name).write_bytes(content)
        profile = BusinessProfile(id=1, name="Test")
        profile.logo_path = name
        return profile

    def test_jpeg_logo_is_not_labelled_png(self):
        from invoice_machine.pdf.generator import get_logo_data_uri

        with tempfile.TemporaryDirectory() as tmpdir:
            logo_dir = Path(tmpdir)
            profile = self._profile_with_logo(
                logo_dir, "logo.jpg", b"\xff\xd8\xff\xe0" + b"\x00" * 32
            )
            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.logo_dir = logo_dir
                assert get_logo_data_uri(profile).startswith("data:image/jpeg;base64,")

    def test_png_logo_is_labelled_png(self):
        from invoice_machine.pdf.generator import get_logo_data_uri

        with tempfile.TemporaryDirectory() as tmpdir:
            logo_dir = Path(tmpdir)
            profile = self._profile_with_logo(
                logo_dir, "logo.png", b"\x89PNG\r\n\x1a\n" + b"\x00" * 32
            )
            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.logo_dir = logo_dir
                assert get_logo_data_uri(profile).startswith("data:image/png;base64,")

    def test_webp_logo_is_labelled_webp(self):
        from invoice_machine.pdf.generator import get_logo_data_uri

        with tempfile.TemporaryDirectory() as tmpdir:
            logo_dir = Path(tmpdir)
            profile = self._profile_with_logo(
                logo_dir, "logo.webp", b"RIFF\x00\x00\x00\x00WEBPVP8 " + b"\x00" * 16
            )
            with patch("invoice_machine.pdf.generator.settings") as mock_settings:
                mock_settings.logo_dir = logo_dir
                assert get_logo_data_uri(profile).startswith("data:image/webp;base64,")


class TestRenderResourceFetching:
    """Real renders, no mocks: the logo must load and nothing else may."""

    # 1x1 transparent PNG.
    PNG = base64.b64decode(
        "iVBORw0KGgoAAAANSUhEUgAAAAEAAAABCAYAAAAfFcSJAAAADUlEQVR42mNkYPhfDwAChwGA60e6kgAAAABJRU5ErkJggg=="
    )

    def test_data_logo_renders_and_file_and_http_are_refused(self, tmp_path, caplog):
        local_png = tmp_path / "secret.png"
        local_png.write_bytes(self.PNG)
        data_uri = "data:image/png;base64," + base64.b64encode(self.PNG).decode()
        html = (
            f'<img src="{data_uri}">'
            f'<img src="{local_png.as_uri()}">'
            '<img src="http://127.0.0.1:9/x.png">'
        )
        out = tmp_path / "out.pdf"

        with caplog.at_level("WARNING", logger="weasyprint"):
            _generate_pdf_sync(html, out)

        assert out.read_bytes().startswith(b"%PDF-")
        refused = [
            r.getMessage() for r in caplog.records if "disallowed protocol" in r.getMessage()
        ]
        assert any(local_png.as_uri() in m for m in refused)
        assert any("http://127.0.0.1:9/x.png" in m for m in refused)
        assert not any("data:" in r.getMessage() for r in caplog.records)


def _document_html(*, items=None, business=None, **fields) -> str:
    """Render the real template for an unsaved invoice.

    ``items`` are (description, price), or (description, price, hours).
    """
    profile = BusinessProfile(
        name="Vale Studio",
        email="hello@vale.example",
        default_payment_instructions="Wire to First Bank",
        payments_enabled=1,
        **(business or {}),
    )
    values = {
        "invoice_number": "20260105-1",
        "document_type": "invoice",
        "status": "sent",
        "client_name": "Dana Reyes",
        "issue_date": date(2026, 1, 5),
        "due_date": date(2026, 2, 4),
        "currency_code": "USD",
        "subtotal": Decimal("2000.00"),
        "total": Decimal("2000.00"),
        "amount_paid": Decimal("0.00"),
        "show_payment_instructions": 1,
        "payment_link_url": "https://pay.example/abc",
        **fields,
    }
    lines = items or [("Website design", Decimal("2000.00"))]
    return render_invoice_html(
        profile,
        Invoice(**values),
        [
            InvoiceItem(
                description=text,
                quantity=Decimal(quantity[0]) if quantity else 1,
                unit_type="hours" if quantity else "qty",
                unit_price=price,
                total=price,
            )
            for text, price, *quantity in lines
        ],
    )


def _lay_out(html: str) -> list:
    """The laid-out pages. Positions are the point: hidden text is still in the PDF."""
    return [page._page_box for page in HTML(string=html).render().pages]


def _text_boxes(box) -> list:
    return [b for b in box.descendants() if isinstance(b, TextBox) and b.text.strip()]


def _text(html: str) -> str:
    """The document's text as a reader sees it, in order, whitespace collapsed."""
    return " ".join(" ".join(b.text for page in _lay_out(html) for b in _text_boxes(page)).split())


class TestDocumentLayout:
    """What the client can read on the page."""

    @pytest.mark.parametrize("lines", [10, 12, 15, 17, 60])
    def test_footer_never_covers_content(self, lines):
        """Item 17, the totals and the bank details used to print under the footer."""
        html = _document_html(
            items=[(f"Reel-{n}", Decimal("100.00")) for n in range(1, lines + 1)],
            notes="Net-thirty",
        )
        visible = []
        for page in _lay_out(html):
            footer = next(
                b for b in page.descendants() if b.element is not None and "footer" in _classes(b)
            )
            in_footer = {id(b) for b in _text_boxes(footer)}
            assert in_footer, "the footer repeats on every page"
            for box in _text_boxes(page):
                if id(box) in in_footer or box.text.startswith(("Page", "20260105-1")):
                    continue
                assert box.position_y + box.height <= footer.position_y, box.text
                visible.append(box.text)

        for expected in ["Reel-17", "Reel-60"] if lines == 60 else [f"Reel-{lines}"]:
            assert expected in visible
        assert "Wire to First Bank" in visible
        assert "Net-thirty" in visible

    def test_page_numbers_and_table_header_on_multi_page_documents_only(self):
        assert "Page 1" not in _text(_document_html())

        pages = _lay_out(
            _document_html(items=[(f"Reel {n}", Decimal("100.00")) for n in range(60)])
        )
        texts = [[b.text for b in _text_boxes(page)] for page in pages]
        assert len(pages) == 3
        for number, text in enumerate(texts, start=1):
            assert f"Page {number} of 3" in "".join(text)
            assert any(t.lower() == "description" for t in text)

    def test_long_words_and_amounts_stay_on_the_page(self):
        """An unbroken URL used to push every amount past the paper's edge."""
        html = _document_html(
            items=[
                ("https://example.com/" + "a" * 180, Decimal("100.00")),
                ("Hours", Decimal("12345678.90")),
            ],
            currency_code="EUR",
            client_reference="PO-" + "7" * 90,
            client_business="N" * 200,
        )
        (page,) = _lay_out(html)
        right_edge = page.width + page.margin_left
        for box in _text_boxes(page):
            assert box.position_x + box.width <= right_edge + 1, box.text
        # Whole in one text box, so the currency did not wrap onto its own line.
        assert "12,345,678.90 EUR" in [box.text for box in _text_boxes(page)]

    def test_long_description_renders_quickly(self):
        """overflow-wrap: anywhere took over 20 seconds on three of these."""
        import time

        started = time.perf_counter()
        _lay_out(_document_html(items=[("Detailed consulting. " * 95, Decimal("1.00"))] * 3))
        assert time.perf_counter() - started < 10


def _classes(box) -> list[str]:
    return (box.element.get("class") or "").split()


class TestDocumentState:
    """The large figure is what is owed now, and only a payable bill asks for money."""

    INVITATIONS = ("Wire to First Bank", "Pay this invoice online")

    def test_unpaid_invoice(self):
        text = _text(_document_html())
        assert "Total Due $2,000.00" in text
        assert all(invitation in text for invitation in self.INVITATIONS)

    def test_part_paid_invoice_leads_with_the_balance(self):
        text = _text(_document_html(amount_paid=Decimal("800.00")))
        assert "Total $2,000.00 Paid \u2212$800.00 Balance Due $1,200.00" in text
        assert "Total Due" not in text
        assert all(invitation in text for invitation in self.INVITATIONS)

    def test_paid_invoice_says_when_and_asks_for_nothing(self):
        text = _text(
            _document_html(
                status="paid",
                amount_paid=Decimal("2000.00"),
                # The evening of the 19th in New York is already the 20th in UTC.
                paid_at=datetime(2026, 1, 20, 1, 30, tzinfo=UTC),
                business={"business_timezone": "America/New_York"},
            )
        )
        assert "Balance Due $0.00 Paid in full on January 19, 2026" in text
        assert not any(invitation in text for invitation in self.INVITATIONS)

    def test_cancelled_invoice_is_marked_and_asks_for_nothing(self):
        text = _text(_document_html(status="cancelled", amount_paid=Decimal("50.00")))
        assert "cancelled" in text.split("Dana Reyes")[0].lower()
        assert "This invoice was cancelled. No payment is due. $50.00 was received." in text
        assert " Due $" not in text
        assert not any(invitation in text for invitation in self.INVITATIONS)

    def test_quote_is_not_a_bill(self):
        text = _text(_document_html(document_type="quote"))
        assert "Quote Total $2,000.00" in text
        assert "Total Due" not in text
        assert not any(invitation in text for invitation in self.INVITATIONS)

    def test_draft_is_not_marked(self):
        """The first email renders while the invoice is still a draft."""
        assert _text(_document_html(status="draft")) == _text(_document_html(status="sent"))

    @pytest.mark.parametrize(
        ("rate", "printed"), [("8.875", "8.875"), ("8.25", "8.25"), ("10.00", "10")]
    )
    def test_tax_rate_prints_exactly_without_padding(self, rate, printed):
        text = _text(
            _document_html(
                tax_enabled=1,
                tax_name="Sales Tax",
                tax_rate=Decimal(rate),
                tax_amount=Decimal("177.50"),
                total=Decimal("2177.50"),
            )
        )
        assert f"Subtotal $2,000.00 Sales Tax ({printed}%) $177.50 Total Due $2,177.50" in text

    def test_quantities_are_not_headed_hours(self):
        """One hourly line used to make the client read 3 logos as 3 hours."""
        price = Decimal("100.00")
        mixed = _text(
            _document_html(items=[("Logo", price), ("Call", price, 1), ("Edit", price, "7.5")])
        )
        hourly = _text(_document_html(items=[("Edit", price, "7.5")]))

        assert "QTY" in mixed and "HOURS" not in mixed
        assert "Logo 1 $100.00" in mixed
        assert "Call 1 hr $100.00" in mixed
        assert "Edit 7.5 hrs $100.00" in mixed
        assert "HOURS" in hourly and "7.5 $100.00" in hourly

    def test_yen_amounts_have_no_decimals(self):
        text = _text(
            _document_html(
                currency_code="JPY",
                items=[("Design", Decimal("1081.00"))],
                subtotal=Decimal("1081.00"),
                total=Decimal("1081.00"),
            )
        )
        assert "Total Due 1,081 JPY" in text
        assert ".00" not in text

    def test_seller_country_and_partial_address(self):
        """The postal code used to vanish along with an empty city."""
        text = _text(_document_html(business={"postal_code": "10115", "country": "Germany"}))
        assert "10115 Germany" in text
