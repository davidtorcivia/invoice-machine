"""Tests for email service functionality."""

import tempfile
from datetime import date
from decimal import Decimal
from pathlib import Path
from unittest.mock import MagicMock, patch

import pytest
from sqlalchemy import update

from invoice_machine.database import BusinessProfile, Invoice
from invoice_machine.email import (
    DEFAULT_BODY_TEMPLATE,
    DEFAULT_SUBJECT_TEMPLATE,
    EmailService,
    _sanitize_email,
    _sanitize_header,
    expand_subject,
    expand_template,
    sanitize_recipients,
)


class TestSanitizeEmail:
    """Tests for email validation and sanitization."""

    def test_valid_email(self):
        assert _sanitize_email("user@example.com") == "user@example.com"
        assert _sanitize_email("user.name@example.com") == "user.name@example.com"
        assert _sanitize_email("user+tag@example.co.uk") == "user+tag@example.co.uk"

    def test_strips_whitespace(self):
        assert _sanitize_email("  user@example.com  ") == "user@example.com"

    def test_rejects_empty(self):
        with pytest.raises(ValueError, match="required"):
            _sanitize_email("")

    def test_rejects_newline_injection(self):
        with pytest.raises(ValueError, match="newline"):
            _sanitize_email("user@example.com\nBcc: attacker@evil.com")

    def test_rejects_carriage_return_injection(self):
        with pytest.raises(ValueError, match="newline"):
            _sanitize_email("user@example.com\rBcc: attacker@evil.com")

    def test_rejects_invalid_format(self):
        with pytest.raises(ValueError, match="Invalid email address format"):
            _sanitize_email("not-an-email")

        with pytest.raises(ValueError, match="Invalid email address format"):
            _sanitize_email("@example.com")

        with pytest.raises(ValueError, match="Invalid email address format"):
            _sanitize_email("user@")


class TestRecipients:
    """Addresses people really have, and the lists they really type."""

    def test_apostrophe_is_allowed(self):
        assert _sanitize_email("m.o'brien@example.ie") == "m.o'brien@example.ie"

    def test_international_domain_is_encoded(self):
        assert _sanitize_email("info@müller.de") == "info@xn--mller-kva.de"

    @pytest.mark.parametrize("address", ["info@straße.de", "a@.com", "a@b..com", "a@b"])
    def test_a_domain_that_would_misdeliver_is_refused(self, address):
        """The stdlib codec turns straße.de into strasse.de, which is someone else."""
        with pytest.raises(ValueError, match="Invalid email address format"):
            _sanitize_email(address)

    def test_a_list_is_split_and_deduplicated(self):
        assert (
            sanitize_recipients("ap@acme.com; jane@acme.com, ap@acme.com")
            == "ap@acme.com, jane@acme.com"
        )

    def test_one_bad_address_refuses_the_list(self):
        with pytest.raises(ValueError, match="nope"):
            sanitize_recipients("ap@acme.com, nope")
        with pytest.raises(ValueError, match="newline"):
            sanitize_recipients("ap@acme.com, x@acme.com\nBcc: evil@evil.example")


class TestSanitizeHeader:
    """Tests for header value sanitization."""

    def test_valid_header(self):
        assert _sanitize_header("Invoice 12345") == "Invoice 12345"
        assert _sanitize_header("Test Business LLC") == "Test Business LLC"

    def test_empty_header(self):
        assert _sanitize_header("") == ""
        assert _sanitize_header(None) == ""

    def test_rejects_newline_injection(self):
        with pytest.raises(ValueError, match="newline"):
            _sanitize_header("Subject\nBcc: attacker@evil.com", "Subject")

    def test_rejects_carriage_return_injection(self):
        with pytest.raises(ValueError, match="newline"):
            _sanitize_header("Subject\rBcc: attacker@evil.com", "Subject")

    def test_removes_control_characters(self):
        result = _sanitize_header("Test\x00Subject")
        assert "\x00" not in result

    def test_allows_tab(self):
        result = _sanitize_header("Item\tDescription")
        assert "\t" in result


class TestExpandTemplate:
    """Tests for email template expansion."""

    @pytest.fixture
    def mock_invoice(self):
        """Create a mock invoice for template testing."""
        invoice = MagicMock(spec=Invoice)
        invoice.invoice_number = "20250115-1"
        invoice.document_type = "invoice"
        invoice.client_name = "John Doe"
        invoice.client_business = "Acme Corp"
        invoice.client_email = "john@acme.com"
        invoice.issue_date = date(2025, 1, 15)
        invoice.due_date = date(2025, 2, 15)
        invoice.subtotal = Decimal("1000.00")
        invoice.total = Decimal("1000.00")
        invoice.currency_code = "USD"
        invoice.items = []
        # Payment state, as every real invoice has.
        invoice.amount_paid = Decimal("0.00")
        invoice.amount_due = Decimal("1000.00")
        invoice.payment_link_url = None
        return invoice

    @pytest.fixture
    def mock_profile(self):
        """Create a mock business profile for template testing."""
        profile = MagicMock(spec=BusinessProfile)
        profile.name = "Jane Smith"
        profile.business_name = "Smith Consulting"
        return profile

    def test_expand_invoice_number(self, mock_invoice, mock_profile):
        result = expand_template("Invoice {invoice_number}", mock_invoice, mock_profile)
        assert result == "Invoice 20250115-1"

    def test_expand_quote_number(self, mock_invoice, mock_profile):
        """Expand quote number placeholder (same as invoice number)."""
        result = expand_template("Quote {quote_number}", mock_invoice, mock_profile)
        assert result == "Quote 20250115-1"

    def test_expand_document_type_invoice(self, mock_invoice, mock_profile):
        result = expand_template("{document_type}", mock_invoice, mock_profile)
        assert result == "Invoice"

        result = expand_template("{document_type_lower}", mock_invoice, mock_profile)
        assert result == "invoice"

    def test_expand_document_type_quote(self, mock_invoice, mock_profile):
        mock_invoice.document_type = "quote"
        result = expand_template("{document_type}", mock_invoice, mock_profile)
        assert result == "Quote"

        result = expand_template("{document_type_lower}", mock_invoice, mock_profile)
        assert result == "quote"

    def test_expand_client_info(self, mock_invoice, mock_profile):
        result = expand_template("{client_name}", mock_invoice, mock_profile)
        assert result == "John Doe"

        result = expand_template("{client_business_name}", mock_invoice, mock_profile)
        assert result == "Acme Corp"

        result = expand_template("{client_email}", mock_invoice, mock_profile)
        assert result == "john@acme.com"

    def test_expand_amounts(self, mock_invoice, mock_profile):
        result = expand_template("{total}", mock_invoice, mock_profile)
        assert "$1,000.00" in result

        result = expand_template("{amount}", mock_invoice, mock_profile)
        assert "$1,000.00" in result

        result = expand_template("{subtotal}", mock_invoice, mock_profile)
        assert "$1,000.00" in result

    def test_expand_dates(self, mock_invoice, mock_profile):
        result = expand_template("{due_date}", mock_invoice, mock_profile)
        assert "February 15, 2025" in result

        result = expand_template("{issue_date}", mock_invoice, mock_profile)
        assert "January 15, 2025" in result

    def test_expand_business_info(self, mock_invoice, mock_profile):
        result = expand_template("{your_name}", mock_invoice, mock_profile)
        assert result == "Jane Smith"

        result = expand_template("{business_name}", mock_invoice, mock_profile)
        assert result == "Smith Consulting"

    def test_expand_line_items(self, mock_invoice, mock_profile):
        mock_items = [
            MagicMock(description="Web Development"),
            MagicMock(description="Logo Design"),
        ]
        mock_invoice.items = mock_items

        result = expand_template("{line_items}", mock_invoice, mock_profile)
        assert "Web Development" in result
        assert "Logo Design" in result

    def test_expand_line_items_fallback(self, mock_invoice, mock_profile):
        mock_invoice.items = []

        result = expand_template("{line_items}", mock_invoice, mock_profile)
        assert result == "services rendered"

    def test_long_line_items_are_cut(self, mock_invoice, mock_profile):
        mock_invoice.items = [MagicMock(description="long words " * 200)]
        result = expand_template("{line_items}", mock_invoice, mock_profile)
        assert len(result) <= 500
        assert result.endswith("...")

    def test_a_multi_line_description_makes_a_one_line_subject(self, mock_invoice, mock_profile):
        """The header check refuses newlines, so this invoice could never be emailed."""
        mock_invoice.items = [MagicMock(description="Design\nPhase 1\r\nPhase 2")]
        subject = expand_subject("For {line_items}", mock_invoice, mock_profile)
        assert subject == "For Design Phase 1 Phase 2"
        assert _sanitize_header(subject) == subject

    def test_payment_summary_says_what_applies(self, mock_invoice, mock_profile):
        mock_invoice.status = "sent"
        mock_profile.payments_enabled = 1

        def summary():
            return expand_template("{payment_summary}", mock_invoice, mock_profile)

        assert summary() == "Amount due: $1,000.00\nDue Date: February 15, 2025"

        mock_invoice.payment_link_url = "https://inv.example/pay/t"
        mock_invoice.amount_paid = Decimal("400.00")
        mock_invoice.amount_due = Decimal("600.00")
        assert summary() == (
            "Amount due: $600.00 of $1,000.00\n"
            "Due Date: February 15, 2025\n"
            "View and pay online: https://inv.example/pay/t"
        )

        # Turned off since: the page still opens, but nobody can pay on it.
        mock_profile.payments_enabled = 0
        assert "\nView online: https://inv.example/pay/t" in summary()
        mock_profile.payments_enabled = 1

        mock_invoice.amount_paid = Decimal("1000.00")
        mock_invoice.amount_due = Decimal("0.00")
        assert summary() == ("Paid in full: $1,000.00\nView online: https://inv.example/pay/t")

        mock_invoice.status = "cancelled"
        assert "No payment is due" in summary()

        mock_invoice.status = "sent"
        mock_invoice.document_type = "quote"
        mock_invoice.quote_response = None
        assert summary() == (
            "Amount: $1,000.00\nValid until: February 15, 2025\n"
            "View and respond online: https://inv.example/pay/t"
        )
        mock_invoice.quote_response = "accepted"
        assert "\nView online: " in summary()

    def test_expand_missing_due_date(self, mock_invoice, mock_profile):
        mock_invoice.due_date = None

        result = expand_template("{due_date}", mock_invoice, mock_profile)
        assert result == "Upon receipt"

    def test_expand_missing_client_name(self, mock_invoice, mock_profile):
        mock_invoice.client_name = None
        mock_invoice.client_business = None

        result = expand_template("{client_name}", mock_invoice, mock_profile)
        assert result == "Client"

    def test_expand_default_subject_template(self, mock_invoice, mock_profile):
        result = expand_template(DEFAULT_SUBJECT_TEMPLATE, mock_invoice, mock_profile)
        assert result == "Invoice 20250115-1"

    def test_expand_default_body_template(self, mock_invoice, mock_profile):
        result = expand_template(DEFAULT_BODY_TEMPLATE, mock_invoice, mock_profile)
        assert "John Doe" in result
        assert "20250115-1" in result
        assert "$1,000.00" in result


class TestEmailService:
    """Tests for EmailService class."""

    @pytest.fixture
    def mock_profile(self):
        """Create a mock business profile with SMTP settings."""
        profile = MagicMock(spec=BusinessProfile)
        profile.name = "Test Business"
        profile.business_name = "Test LLC"
        profile.smtp_enabled = True
        profile.smtp_host = "smtp.example.com"
        profile.smtp_port = 587
        profile.smtp_from_email = "invoice@test.com"
        profile.smtp_from_name = "Test Business"
        profile.smtp_username = "user@test.com"
        profile.smtp_password = "password123"
        profile.smtp_use_tls = True
        profile.email_subject_template = None
        profile.email_body_template = None
        return profile

    @pytest.fixture
    def mock_invoice(self):
        """Create a mock invoice for email testing."""
        invoice = MagicMock(spec=Invoice)
        invoice.invoice_number = "20250115-1"
        invoice.document_type = "invoice"
        invoice.client_name = "John Doe"
        invoice.client_business = "Acme Corp"
        invoice.client_email = "john@acme.com"
        invoice.issue_date = date(2025, 1, 15)
        invoice.due_date = date(2025, 2, 15)
        invoice.subtotal = Decimal("1000.00")
        invoice.total = Decimal("1000.00")
        invoice.currency_code = "USD"
        invoice.pdf_path = "pdfs/20250115-1.pdf"
        invoice.items = []
        # Payment state, as every real invoice has.
        invoice.amount_paid = Decimal("0.00")
        invoice.amount_due = Decimal("1000.00")
        invoice.payment_link_url = None
        return invoice

    def test_validate_config_smtp_disabled(self, mock_profile):
        mock_profile.smtp_enabled = False
        service = EmailService(mock_profile)

        with pytest.raises(ValueError, match="not enabled"):
            service._validate_config()

    def test_validate_config_missing_host(self, mock_profile):
        mock_profile.smtp_host = None
        service = EmailService(mock_profile)

        with pytest.raises(ValueError, match="host is not configured"):
            service._validate_config()

    def test_validate_config_missing_from_email(self, mock_profile):
        mock_profile.smtp_from_email = None
        service = EmailService(mock_profile)

        with pytest.raises(ValueError, match="from email is not configured"):
            service._validate_config()

    def test_validate_config_success(self, mock_profile):
        service = EmailService(mock_profile)
        service._validate_config()  # Should not raise

    @pytest.mark.asyncio
    async def test_send_invoice_no_recipient(self, mock_profile, mock_invoice):
        mock_invoice.client_email = None
        service = EmailService(mock_profile)

        result = await service.send_invoice(mock_invoice)

        assert result["success"] is False
        assert "No recipient email" in result["error"]

    @pytest.mark.asyncio
    async def test_send_invoice_no_pdf(self, mock_profile, mock_invoice):
        mock_invoice.pdf_path = None
        service = EmailService(mock_profile)

        result = await service.send_invoice(mock_invoice)

        assert result["success"] is False
        assert "PDF not generated" in result["error"]

    @pytest.mark.asyncio
    async def test_send_invoice_pdf_not_found(self, mock_profile, mock_invoice):
        service = EmailService(mock_profile)

        with patch("invoice_machine.email.settings") as mock_settings:
            mock_settings.pdf_dir = Path("/nonexistent/pdfs")

            result = await service.send_invoice(mock_invoice)

            assert result["success"] is False
            assert "PDF not found" in result["error"]

    @pytest.mark.asyncio
    async def test_send_invoice_success(self, mock_profile, mock_invoice):
        service = EmailService(mock_profile)

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            pdf_dir = data_dir / "pdfs"
            pdf_dir.mkdir()
            pdf_file = pdf_dir / "20250115-1.pdf"
            pdf_file.write_bytes(b"%PDF-1.4 fake content")

            with patch("invoice_machine.email.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir

                with patch.object(service, "_send_email_sync", return_value=[]):
                    with patch(
                        "invoice_machine.email.run_in_threadpool",
                        side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs),
                    ):
                        result = await service.send_invoice(mock_invoice)

                        assert result["success"] is True
                        assert result["recipient"] == "john@acme.com"
                        assert result["invoice_number"] == "20250115-1"

    @pytest.mark.asyncio
    async def test_send_invoice_with_override_recipient(self, mock_profile, mock_invoice):
        service = EmailService(mock_profile)

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            pdf_dir = data_dir / "pdfs"
            pdf_dir.mkdir()
            pdf_file = pdf_dir / "20250115-1.pdf"
            pdf_file.write_bytes(b"%PDF-1.4 fake content")

            with patch("invoice_machine.email.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir

                with patch.object(service, "_send_email_sync", return_value=[]):
                    with patch(
                        "invoice_machine.email.run_in_threadpool",
                        side_effect=lambda fn, *args, **kwargs: fn(*args, **kwargs),
                    ):
                        result = await service.send_invoice(
                            mock_invoice, recipient_email="other@example.com"
                        )

                        assert result["success"] is True
                        assert result["recipient"] == "other@example.com"

    @pytest.mark.asyncio
    async def test_send_invoice_smtp_error(self, mock_profile, mock_invoice):
        service = EmailService(mock_profile)

        with tempfile.TemporaryDirectory() as tmpdir:
            data_dir = Path(tmpdir)
            pdf_dir = data_dir / "pdfs"
            pdf_dir.mkdir()
            pdf_file = pdf_dir / "20250115-1.pdf"
            pdf_file.write_bytes(b"%PDF-1.4 fake content")

            with patch("invoice_machine.email.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir

                with patch(
                    "invoice_machine.email.run_in_threadpool",
                    side_effect=Exception("SMTP connection failed"),
                ):
                    result = await service.send_invoice(mock_invoice)

                    assert result["success"] is False
                    assert "SMTP connection failed" in result["error"]

    @pytest.mark.asyncio
    async def test_test_connection_success(self, mock_profile):
        service = EmailService(mock_profile)

        with patch(
            "invoice_machine.email.run_in_threadpool",
            side_effect=lambda fn: fn(),
        ):
            # Neutralize the SSRF/DNS guard; this test covers connection logic.
            with patch("invoice_machine.email._validate_smtp_target"):
                with patch("smtplib.SMTP") as mock_smtp:
                    mock_smtp.return_value.__enter__ = MagicMock()
                    mock_smtp.return_value.__exit__ = MagicMock()

                    result = await service.test_connection()

                    assert result["success"] is True
                    assert "Successfully connected" in result["message"]

    @pytest.mark.asyncio
    async def test_test_connection_blocks_internal_host(self, mock_profile):
        """SSRF guard: SMTP host resolving to loopback is rejected."""
        mock_profile.smtp_host = "localhost"
        service = EmailService(mock_profile)

        result = await service.test_connection()
        assert result["success"] is False
        assert "disallowed" in result["error"].lower()

    def test_validate_smtp_target_blocks_metadata_and_loopback(self):
        from invoice_machine.email import _validate_smtp_target

        for bad in ("127.0.0.1", "169.254.169.254", "0.0.0.0"):
            with pytest.raises(ValueError, match="disallowed"):
                _validate_smtp_target(bad, 587)

    @pytest.mark.asyncio
    async def test_test_connection_failure(self, mock_profile):
        service = EmailService(mock_profile)

        with patch(
            "invoice_machine.email.run_in_threadpool",
            side_effect=Exception("Connection refused"),
        ):
            result = await service.test_connection()

            assert result["success"] is False
            assert "Connection refused" in result["error"]

    def test_get_smtp_password_encrypted(self, mock_profile):
        mock_profile.smtp_password = "enc:encrypted_data"
        service = EmailService(mock_profile)

        with patch("invoice_machine.email.decrypt_credential", return_value="decrypted_password"):
            result = service._get_smtp_password()
            assert result == "decrypted_password"

    def test_get_smtp_password_none(self, mock_profile):
        mock_profile.smtp_password = None
        service = EmailService(mock_profile)

        result = service._get_smtp_password()
        assert result is None

    def test_get_smtp_password_decryption_failure(self, mock_profile):
        """A ciphertext that cannot be decrypted is not used as the password."""
        mock_profile.smtp_password = "enc:not-a-real-token"
        service = EmailService(mock_profile)

        with patch(
            "invoice_machine.email.decrypt_credential", side_effect=ValueError("Decrypt failed")
        ):
            with pytest.raises(ValueError, match="could not be decrypted"):
                service._get_smtp_password()

    def test_starttls_verifies_certificates(self, mock_profile):
        """STARTTLS must use a default SSL context (CERT_REQUIRED), not CERT_NONE."""
        import ssl

        service = EmailService(mock_profile)
        server = MagicMock()

        with (
            patch("invoice_machine.email._validate_smtp_target"),
            patch("smtplib.SMTP", return_value=server) as smtp_cls,
        ):
            service._send_email_sync("to@example.com", "Subject", "Body")

        smtp_cls.assert_called_once()
        server.starttls.assert_called_once()
        context = server.starttls.call_args.kwargs.get("context")
        assert context is not None
        assert context.verify_mode == ssl.CERT_REQUIRED

    def test_a_failed_quit_after_an_accepted_message_is_still_a_send(self, mock_profile):
        """Reporting it unsent would make the reminder sweep send it again."""
        import smtplib

        service = EmailService(mock_profile)
        server = MagicMock()
        server.quit.side_effect = smtplib.SMTPResponseException(421, b"closing")

        with (
            patch("invoice_machine.email._validate_smtp_target"),
            patch("smtplib.SMTP", return_value=server),
        ):
            assert service._send_email_sync("to@example.com", "Subject", "Body") == []

        server.send_message.assert_called_once()
        server.close.assert_called_once()

    def test_a_refused_message_still_raises_and_closes(self, mock_profile):
        import smtplib

        service = EmailService(mock_profile)
        server = MagicMock()
        server.send_message.side_effect = smtplib.SMTPRecipientsRefused({})

        with (
            patch("invoice_machine.email._validate_smtp_target"),
            patch("smtplib.SMTP", return_value=server),
            pytest.raises(smtplib.SMTPRecipientsRefused),
        ):
            service._send_email_sync("to@example.com", "Subject", "Body")

        server.quit.assert_called_once()

    @pytest.mark.asyncio
    async def test_send_invoice_rejects_path_escape(self, mock_profile, mock_invoice):
        """A stored pdf_path must not be able to walk out of the PDF directory."""
        mock_invoice.pdf_path = "pdfs/../../etc/passwd"
        service = EmailService(mock_profile)

        with tempfile.TemporaryDirectory() as tmpdir:
            pdf_dir = Path(tmpdir) / "pdfs"
            pdf_dir.mkdir()
            with patch("invoice_machine.email.settings") as mock_settings:
                mock_settings.pdf_dir = pdf_dir
                result = await service.send_invoice(mock_invoice)

        assert result["success"] is False
        assert "PDF not found" in result["error"]


class TestFromHeaderConstruction:
    """The From header must be built with formataddr, not string interpolation."""

    def _service_with_from_name(self, from_name: str):
        from invoice_machine.database import BusinessProfile
        from invoice_machine.email import EmailService

        profile = BusinessProfile(
            id=1,
            name="Test",
            smtp_enabled=1,
            smtp_host="smtp.example.com",
            smtp_port=587,
            smtp_from_email="billing@example.com",
            smtp_from_name=from_name,
            smtp_use_tls=1,
        )
        return EmailService(profile)

    def _capture_message(self, service):
        """Run _send_email_sync with SMTP stubbed and return the built message."""
        captured = {}

        class _FakeServer:
            def __enter__(self):
                return self

            def __exit__(self, *exc):
                return False

            def starttls(self, context=None):
                pass

            def login(self, *args):
                pass

            def send_message(self, msg):
                captured["msg"] = msg

            def quit(self):
                pass

        with (
            patch("invoice_machine.email._validate_smtp_target"),
            patch("invoice_machine.email.smtplib.SMTP", return_value=_FakeServer()),
        ):
            service._send_email_sync("client@example.com", "Subject", "Body")
        return captured["msg"]

    def test_display_name_with_angle_brackets_cannot_forge_an_address(self):
        """A display name containing <> must not inject a second address."""
        service = self._service_with_from_name("Evil <attacker@evil.example>")
        msg = self._capture_message(service)

        from email.utils import getaddresses

        addresses = [addr for _name, addr in getaddresses([msg["From"]]) if addr]
        assert addresses == ["billing@example.com"]

    def test_display_name_with_comma_stays_one_address(self):
        """A comma in the display name must be quoted, not treated as a separator."""
        service = self._service_with_from_name("Doe, Jane")
        msg = self._capture_message(service)

        from email.utils import getaddresses

        addresses = [addr for _name, addr in getaddresses([msg["From"]]) if addr]
        assert addresses == ["billing@example.com"]

    def test_message_has_a_date_and_an_id_on_the_senders_domain(self):
        from email.utils import parsedate_to_datetime

        msg = self._capture_message(self._service_with_from_name("Acme"))
        assert parsedate_to_datetime(msg["Date"]).tzinfo is not None
        assert msg["Message-ID"].endswith("@example.com>")

    @pytest.mark.parametrize("implicit_tls", [False, True])
    def test_every_connection_has_a_timeout(self, implicit_tls):
        """smtplib waits forever by default on a server that says nothing."""
        service = self._service_with_from_name("Acme")
        service.profile.smtp_port = 465 if implicit_tls else 587
        service.profile.smtp_use_tls = 1
        name = "SMTP_SSL" if implicit_tls else "SMTP"
        with (
            patch("invoice_machine.email._validate_smtp_target"),
            patch(f"invoice_machine.email.smtplib.{name}") as smtp,
        ):
            smtp.return_value.send_message.return_value = {}
            service._send_email_sync("client@example.com", "Subject", "Body")
        assert smtp.call_args.kwargs["timeout"] > 0

    def test_plain_display_name_is_preserved(self):
        service = self._service_with_from_name("Acme Billing")
        msg = self._capture_message(service)
        assert "Acme Billing" in msg["From"]
        assert "billing@example.com" in msg["From"]


class TestSendInvoiceEmailFlow:
    """Tests for the shared send-an-invoice-by-email orchestration."""

    @pytest.fixture(autouse=True)
    def no_pdf_render(self, monkeypatch):
        from unittest.mock import AsyncMock

        monkeypatch.setattr("invoice_machine.pdf.generator.store_invoice_pdf", AsyncMock())

    @pytest.mark.asyncio
    async def test_refuses_when_smtp_is_disabled(self, db_session, business_profile, client_record):
        from invoice_machine.service.email import send_invoice_email
        from invoice_machine.service.invoices import InvoiceService

        invoice = await InvoiceService.create_invoice(
            db_session,
            client_id=client_record.id,
            items=[{"description": "x", "quantity": 1, "unit_price": "10"}],
        )
        result = await send_invoice_email(db_session, invoice.id)

        assert result["success"] is False
        assert "SMTP" in result["error"]

    @pytest.mark.asyncio
    async def test_missing_invoice_is_flagged_not_found(self, db_session, business_profile):
        from invoice_machine.service.email import send_invoice_email

        business_profile.smtp_enabled = 1
        await db_session.commit()

        result = await send_invoice_email(db_session, 999999)

        assert result["not_found"] is True

    @pytest.mark.asyncio
    async def test_successful_send_moves_a_draft_to_sent(
        self, db_session, business_profile, invoice_with_client, monkeypatch
    ):
        from unittest.mock import AsyncMock

        from invoice_machine.service.email import send_invoice_email

        business_profile.smtp_enabled = 1
        await db_session.commit()
        monkeypatch.setattr(
            "invoice_machine.email.EmailService.send_invoice",
            AsyncMock(return_value={"success": True, "recipient": "john@acme.com"}),
        )

        result = await send_invoice_email(db_session, invoice_with_client.id)

        assert result["status_updated"] == "sent"
        await db_session.refresh(invoice_with_client)
        assert invoice_with_client.status == "sent"

    @pytest.mark.asyncio
    async def test_failed_send_leaves_the_invoice_a_draft(
        self, db_session, business_profile, invoice_with_client, monkeypatch
    ):
        from unittest.mock import AsyncMock

        from invoice_machine.service.email import send_invoice_email

        business_profile.smtp_enabled = 1
        await db_session.commit()
        monkeypatch.setattr(
            "invoice_machine.email.EmailService.send_invoice",
            AsyncMock(return_value={"success": False, "error": "connection refused"}),
        )

        result = await send_invoice_email(db_session, invoice_with_client.id)

        assert "status_updated" not in result
        await db_session.refresh(invoice_with_client)
        assert invoice_with_client.status == "draft"


class TestDeliveryRecord:
    """Every outcome of the one delivery path is written to the invoice's history."""

    @pytest.fixture
    def smtp(self, monkeypatch, business_profile):
        """Real EmailService with rendering and the mail server stubbed out."""
        from types import SimpleNamespace

        state = SimpleNamespace(sent=[], rendered=[], error=None)

        async def render(session, invoice):
            state.rendered.append(invoice.payment_link_url)
            # Pinned and committed like the real one, which leaves updated_at alone.
            await session.execute(
                update(Invoice)
                .where(Invoice.id == invoice.id)
                .values(pdf_path="x.pdf", updated_at=Invoice.updated_at)
            )
            await session.commit()

        def deliver(self, to_email, subject, body, *args, **kwargs):
            if state.error:
                raise state.error
            state.sent.append(SimpleNamespace(to=to_email, subject=subject, body=body))
            return []

        monkeypatch.setattr("invoice_machine.pdf.generator.store_invoice_pdf", render)
        monkeypatch.setattr("invoice_machine.email.confined_file", lambda *a, **k: Path(__file__))
        monkeypatch.setattr(EmailService, "_send_email_sync", deliver)
        business_profile.smtp_enabled = 1
        business_profile.smtp_host = "smtp.example.com"
        business_profile.smtp_from_email = "billing@example.com"
        return state

    @pytest.mark.asyncio
    async def test_success_records_the_email_and_first_sent_at_once(
        self, db_session, business_profile, invoice_with_client, smtp
    ):
        from invoice_machine.service.email import send_invoice_email
        from invoice_machine.service.events import list_events

        invoice_with_client.status = "sent"
        await db_session.commit()
        await db_session.refresh(invoice_with_client)
        updated_at = invoice_with_client.updated_at

        result = await send_invoice_email(db_session, invoice_with_client.id)

        assert result["success"] is True, result
        (event,) = await list_events(db_session, invoice_with_client.id)
        assert event["type"] == "emailed"
        assert event["detail"] == {"recipient": "john@acme.com", "subject": smtp.sent[0].subject}
        await db_session.refresh(invoice_with_client)
        first = invoice_with_client.first_sent_at
        assert first is not None
        # Bumping it would mark the PDF that was just sent as stale.
        assert invoice_with_client.updated_at == updated_at

        await send_invoice_email(db_session, invoice_with_client.id)
        await db_session.refresh(invoice_with_client)
        assert invoice_with_client.first_sent_at == first

    @pytest.mark.asyncio
    @pytest.mark.parametrize("cause", ["smtp", "render", "disabled"])
    async def test_every_failure_is_recorded_once_with_its_source(
        self, db_session, business_profile, invoice_with_client, smtp, monkeypatch, cause
    ):
        from invoice_machine.service.email import send_invoice_email
        from invoice_machine.service.events import list_events

        if cause == "smtp":
            smtp.error = OSError("connection refused")
        elif cause == "disabled":
            business_profile.smtp_enabled = 0
        else:

            async def explode(session, invoice):
                raise RuntimeError("renderer exploded")

            monkeypatch.setattr("invoice_machine.pdf.generator.store_invoice_pdf", explode)
        await db_session.commit()

        result = await send_invoice_email(db_session, invoice_with_client.id, source="schedule")

        assert result["success"] is False
        assert result["event_recorded"] is True
        (event,) = await list_events(db_session, invoice_with_client.id)
        assert event["type"] == "email_failed"
        assert event["detail"] == {
            "error": result["error"],
            "recipient": "john@acme.com",
            "source": "schedule",
        }
        await db_session.refresh(invoice_with_client)
        assert invoice_with_client.first_sent_at is None

    @pytest.mark.asyncio
    async def test_a_corrected_client_address_reaches_issued_invoices(
        self, db_session, business_profile, client_record, invoice_with_client, smtp
    ):
        from invoice_machine.service.email import preview_invoice_email, send_invoice_email

        client_record.email = "corrected@acme.com"
        await db_session.commit()

        preview = await preview_invoice_email(db_session, invoice_with_client.id)
        await send_invoice_email(db_session, invoice_with_client.id)
        await send_invoice_email(db_session, invoice_with_client.id, recipient_email="cfo@acme.com")
        client_record.email = None
        await db_session.commit()
        await send_invoice_email(db_session, invoice_with_client.id)

        assert preview["recipient_email"] == "corrected@acme.com"
        assert [mail.to for mail in smtp.sent] == [
            "corrected@acme.com",
            "cfo@acme.com",
            invoice_with_client.client_email,
        ]

    @pytest.mark.asyncio
    async def test_the_pay_link_exists_before_the_render_without_calling_stripe(
        self, db_session, business_profile, invoice_with_client, smtp, monkeypatch
    ):
        from unittest.mock import AsyncMock

        from invoice_machine.service.email import send_invoice_email

        stripe = AsyncMock()
        monkeypatch.setattr("invoice_machine.service.stripe_links.create_payment_link", stripe)
        business_profile.payments_enabled = 1
        business_profile.app_base_url = "https://inv.example"
        await db_session.commit()

        await send_invoice_email(db_session, invoice_with_client.id)

        assert smtp.rendered[0].startswith("https://inv.example/pay/")
        assert f"View and pay online: {smtp.rendered[0]}" in smtp.sent[0].body
        assert stripe.await_count == 0

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("enabled", "base_url"),
        [(0, "https://inv.example"), (1, "http://localhost:8080"), (1, "http://127.0.0.1")],
    )
    async def test_no_link_when_it_would_not_work_for_the_client(
        self, db_session, business_profile, invoice_with_client, smtp, enabled, base_url
    ):
        from invoice_machine.service.email import send_invoice_email

        business_profile.payments_enabled = enabled
        business_profile.app_base_url = base_url
        await db_session.commit()

        result = await send_invoice_email(db_session, invoice_with_client.id)

        assert result["success"] is True
        assert smtp.rendered == [None]
        assert "online" not in smtp.sent[0].body

    @pytest.mark.asyncio
    async def test_send_reminder_now_marks_what_has_elapsed(
        self, db_session, business_profile, invoice_with_client, smtp
    ):
        """Works with the schedule off, and stops the sweep chasing again that day."""
        import json
        from datetime import timedelta

        from invoice_machine.service.events import list_events
        from invoice_machine.service.reminders import (
            business_now,
            send_due_reminders,
            send_reminder_now,
        )

        today = business_now(business_profile).date()
        invoice_with_client.status = "overdue"
        invoice_with_client.issue_date = today - timedelta(days=40)
        invoice_with_client.due_date = today - timedelta(days=8)
        business_profile.reminder_offsets = json.dumps([-3, 1, 7, 14])
        await db_session.commit()

        result = await send_reminder_now(db_session, invoice_with_client.id)

        assert result["success"] is True, result
        assert "8 days overdue" in smtp.sent[0].subject + smtp.sent[0].body
        await db_session.refresh(invoice_with_client)
        assert invoice_with_client.reminders_sent_list == [-3, 1, 7]
        assert [e["type"] for e in await list_events(db_session, invoice_with_client.id)] == [
            "reminder_sent"
        ]
        business_profile.reminders_enabled = 1
        await db_session.commit()
        assert await send_due_reminders(db_session) == []

    @pytest.mark.asyncio
    async def test_the_sweep_records_its_offset(
        self, db_session, business_profile, invoice_with_client, smtp
    ):
        import json
        from datetime import timedelta

        from invoice_machine.service.events import list_events
        from invoice_machine.service.reminders import business_now, send_due_reminders

        today = business_now(business_profile).date()
        invoice_with_client.status = "overdue"
        invoice_with_client.issue_date = today - timedelta(days=40)
        invoice_with_client.due_date = today - timedelta(days=8)
        business_profile.reminder_offsets = json.dumps([1, 7, 14])
        business_profile.reminders_enabled = 1
        await db_session.commit()
        invoice_id = invoice_with_client.id

        results = await send_due_reminders(db_session)

        assert [r["success"] for r in results] == [True], results
        (event,) = await list_events(db_session, invoice_id)
        assert event["type"] == "reminder_sent"
        assert event["detail"]["offset"] == 7
        assert event["detail"]["recipient"] == "john@acme.com"

    @pytest.mark.asyncio
    async def test_an_invoice_due_on_receipt_is_not_chased_the_day_it_is_sent(
        self, db_session, business_profile, invoice_with_client, smtp
    ):
        import json
        from datetime import timedelta

        from invoice_machine.service.email import send_invoice_email
        from invoice_machine.service.reminders import business_now, send_due_reminders

        today = business_now(business_profile).date()
        # Drafted and due last week, first emailed today.
        invoice_with_client.issue_date = today - timedelta(days=9)
        invoice_with_client.due_date = today - timedelta(days=8)
        business_profile.reminder_offsets = json.dumps([-3, 1, 7, 14])
        business_profile.reminders_enabled = 1
        await db_session.commit()
        await send_invoice_email(db_session, invoice_with_client.id)

        assert await send_due_reminders(db_session) == []
        later = await send_due_reminders(db_session, today=today + timedelta(days=6))
        assert [r["offset"] for r in later] == [14]

    @pytest.mark.asyncio
    @pytest.mark.parametrize(
        ("change", "message"),
        [
            ({"status": "draft"}, "Only sent or overdue"),
            ({"status": "cancelled"}, "Only sent or overdue"),
            ({"document_type": "quote", "status": "sent"}, "not quotes"),
            ({"due_date": None, "status": "sent"}, "no due date"),
        ],
    )
    async def test_send_reminder_now_refuses_what_cannot_be_chased(
        self, db_session, business_profile, invoice_with_client, smtp, change, message
    ):
        from invoice_machine.service.reminders import send_reminder_now

        for key, value in change.items():
            setattr(invoice_with_client, key, value)
        await db_session.commit()

        result = await send_reminder_now(db_session, invoice_with_client.id)

        assert message in result["error"]
        assert smtp.sent == []
