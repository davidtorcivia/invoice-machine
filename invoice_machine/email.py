"""Email service for sending invoices via SMTP."""

import logging
import re
import smtplib
import ssl
from email import encoders
from email.mime.base import MIMEBase
from email.mime.multipart import MIMEMultipart
from email.mime.text import MIMEText
from email.utils import formataddr, formatdate, make_msgid
from functools import partial
from pathlib import Path
from typing import Any

from starlette.concurrency import run_in_threadpool

from invoice_machine.config import get_settings
from invoice_machine.crypto import UnencryptedCredentialError, decrypt_credential
from invoice_machine.database import BusinessProfile, Invoice
from invoice_machine.service.common import format_currency, takes_online_payment
from invoice_machine.utils import confined_file, refuse_disallowed_host, sanitize_filename_component

settings = get_settings()
logger = logging.getLogger(__name__)

# Per network operation. smtplib waits forever by default, so a mail server that
# accepts the connection and then says nothing would hang the caller.
SMTP_SEND_TIMEOUT_SECONDS = 30
# For the answer to a complete message. Many servers scan the attachment before they
# accept it, and giving up then leaves nobody knowing whether it was delivered.
SMTP_ACCEPT_TIMEOUT_SECONDS = 300
SMTP_TEST_TIMEOUT_SECONDS = 10

# The last label may be an internationalized one, which is not purely letters.
EMAIL_REGEX = re.compile(
    r"[a-zA-Z0-9._%+'-]+@(?:[a-zA-Z0-9-]+\.)+(?:xn--[a-zA-Z0-9-]+|[a-zA-Z]{2,})"
)


class DeliveryUnknownError(Exception):
    """The mail server got the whole message but never said whether it accepted it."""


def _send_data(server: smtplib.SMTP, msg: Any) -> tuple[int, bytes]:
    """smtplib's data(), but losing the final answer is a DeliveryUnknownError.

    smtplib raises the same SMTPServerDisconnected for a connection lost at any point.
    Sending again is safe for all of them but this one.
    """
    code, reply = server.docmd("data")
    if code != 354:
        raise smtplib.SMTPDataError(code, reply)
    if not msg.endswith(b"\r\n"):
        msg += b"\r\n"
    server.send(re.sub(rb"(?m)^\.", b"..", msg))
    if server.sock is not None:
        server.sock.settimeout(SMTP_ACCEPT_TIMEOUT_SECONDS)
    try:
        # Sent apart from the body: until this line the server must discard the message.
        server.send(b".\r\n")
        answer = server.getreply()
    except (smtplib.SMTPServerDisconnected, OSError) as exc:
        raise DeliveryUnknownError(
            "The mail server did not confirm the message, so it may have been delivered. "
            "Check before sending it again."
        ) from exc
    if server.sock is not None:
        server.sock.settimeout(SMTP_SEND_TIMEOUT_SECONDS)
    return answer


def _validate_smtp_target(host: str, port: int) -> None:
    refuse_disallowed_host(host, port, kind="SMTP host")


def _delivery_error(exc: Exception) -> str:
    """The failure in words the owner can act on.

    It is shown on the invoice and the dashboard, where str() of an smtplib error reads
    "{'a@b.com': (550, b'no such user')}".
    """
    reply: object = None
    if isinstance(exc, smtplib.SMTPRecipientsRefused):
        refusals = [refusal for refusal in exc.recipients.values() if len(refusal) > 1]
        reply = refusals[0][1] if refusals else None
        text = "The mail server refused the address"
    elif isinstance(exc, smtplib.SMTPResponseException):
        reply = exc.smtp_error
        text = f"The mail server refused the message ({exc.smtp_code})"
        if isinstance(exc, smtplib.SMTPAuthenticationError):
            text = "The mail server refused the username or password"
    else:
        return str(exc) or type(exc).__name__
    if isinstance(reply, bytes):
        reply = reply.decode("utf-8", "replace")
    return f"{text}: {' '.join(str(reply).split())}" if reply else text


def require_password_for_new_smtp_destination(profile: BusinessProfile, updates: dict) -> None:
    """Refuse to send the stored SMTP password anywhere new without re-entering it.

    API keys can edit SMTP settings but never read the password, so without this
    a key could point the saved password at its own server or turn TLS off.
    """
    if "smtp_password" in updates or not profile.smtp_password:
        return
    changed = (
        ("smtp_host" in updates and updates["smtp_host"] != profile.smtp_host)
        or ("smtp_port" in updates and updates["smtp_port"] != (profile.smtp_port or 587))
        or ("smtp_username" in updates and updates["smtp_username"] != profile.smtp_username)
        or ("smtp_use_tls" in updates and not updates["smtp_use_tls"] and profile.smtp_use_tls)
    )
    if changed:
        raise ValueError(
            "Re-enter the SMTP password when changing the host, port, username, or TLS setting."
        )


def _sanitize_email(email: str) -> str:
    """Validate an address and reject anything that could inject a header."""
    if not email:
        raise ValueError("Email address is required")

    email = email.strip()

    if "\n" in email or "\r" in email:
        raise ValueError("Invalid email address: contains newline characters")

    local, _, domain = email.rpartition("@")
    address = f"{local}@{_ascii_domain(domain)}"
    if not EMAIL_REGEX.fullmatch(address):
        raise ValueError(f"Invalid email address format: {email}")

    return address


def _ascii_domain(domain: str) -> str:
    """The domain as mail servers need it; "" when it has no faithful ASCII form."""
    if domain.isascii():
        return domain
    try:
        encoded = domain.encode("idna").decode("ascii")
        # Python's codec is IDNA 2003, which turns "straße" into "strasse": someone
        # else's domain. Refuse anything that does not survive the round trip.
        faithful = encoded.encode("ascii").decode("idna") == domain.lower()
    except UnicodeError:
        return ""
    return encoded if faithful else ""


def sanitize_recipients(value: str) -> str:
    """Validate one or more addresses separated by commas or semicolons."""
    addresses = [part for part in re.split(r"[,;]", value or "") if part.strip()]
    if not addresses:
        raise ValueError("Email address is required")
    return ", ".join(dict.fromkeys(_sanitize_email(address) for address in addresses))


def _sanitize_header(value: str, field_name: str = "Header") -> str:
    """Strip control characters from a header value and reject newlines."""
    if not value:
        return ""

    if "\n" in value or "\r" in value:
        raise ValueError(f"Invalid {field_name}: contains newline characters")

    sanitized = "".join(c for c in value if ord(c) >= 32 or c == "\t")

    return sanitized


DEFAULT_SUBJECT_TEMPLATE = "{document_type} {invoice_number}"
DEFAULT_BODY_TEMPLATE = """Dear {client_name},

Please find attached {document_type_lower} {invoice_number} for {line_items}.

{payment_summary}

Thank you for your business!

Best regards,
{your_name}"""

# Every placeholder expand_template fills; the template settings list them to users.
TEMPLATE_PLACEHOLDERS = (
    "{invoice_number}",
    "{quote_number}",
    "{document_type}",
    "{document_type_lower}",
    "{client_name}",
    "{client_business_name}",
    "{client_email}",
    "{total}",
    "{amount}",
    "{subtotal}",
    "{amount_paid}",
    "{amount_due}",
    "{payment_link}",
    "{document_link}",
    "{payment_summary}",
    "{due_date}",
    "{issue_date}",
    "{your_name}",
    "{business_name}",
    "{line_items}",
)

# Three long descriptions otherwise make a 6,000-character opening sentence.
_MAX_LINE_ITEMS_LENGTH = 500


def _payment_summary(invoice: "Invoice", profile: "BusinessProfile", due_date: str) -> str:
    """What the reader owes, by when, and where to see it: the facts the PDF shows.

    One block rather than separate placeholders, because which lines apply depends
    on the document: a quote is valid until a date, a cancelled or paid invoice asks
    for nothing, and the last line appears only once there is a link.
    """
    is_quote = getattr(invoice, "document_type", "invoice") == "quote"
    total = format_currency(invoice.total, invoice.currency_code)
    link_label = "View online"
    if invoice.status == "cancelled":
        lines = [
            f"This {'quote' if is_quote else 'invoice'} has been cancelled. No payment is due."
        ]
    elif is_quote:
        lines = [f"Amount: {total}"]
        if invoice.due_date:
            lines.append(f"Valid until: {due_date}")
        if not invoice.quote_response:
            link_label = "View and respond online"
    elif invoice.amount_due <= 0 and invoice.total > 0:
        lines = [f"Paid in full: {total}"]
    else:
        amount_due = format_currency(invoice.amount_due, invoice.currency_code)
        part_paid = (invoice.amount_paid or 0) > 0
        lines = [
            f"Amount due: {amount_due} of {total}" if part_paid else f"Amount due: {amount_due}",
            f"Due Date: {due_date}",
        ]
        if takes_online_payment(profile, invoice):
            link_label = "View and pay online"
    if invoice.payment_link_url:
        lines.append(f"{link_label}: {invoice.payment_link_url}")
    return "\n".join(lines)


def expand_template(template: str, invoice: "Invoice", profile: "BusinessProfile") -> str:
    """Expand template placeholders with invoice and profile data."""
    doc_type = "Quote" if getattr(invoice, "document_type", "invoice") == "quote" else "Invoice"
    total_formatted = format_currency(invoice.total, invoice.currency_code)
    subtotal_formatted = format_currency(invoice.subtotal, invoice.currency_code)
    due_date_str = invoice.due_date.strftime("%B %d, %Y") if invoice.due_date else "Upon receipt"
    issue_date_str = invoice.issue_date.strftime("%B %d, %Y") if invoice.issue_date else ""

    # The items relationship may not be loaded; a lazy load can fail under async.
    try:
        items = invoice.items or []
        if items:
            line_items_text = ", ".join(item.description for item in items)
        else:
            line_items_text = "services rendered"
    except Exception:
        line_items_text = "services rendered"
    if len(line_items_text) > _MAX_LINE_ITEMS_LENGTH:
        line_items_text = line_items_text[: _MAX_LINE_ITEMS_LENGTH - 3].rstrip() + "..."

    amount_due_formatted = format_currency(invoice.amount_due, invoice.currency_code)
    amount_paid_formatted = format_currency(invoice.amount_paid or 0, invoice.currency_code)
    # Templates write "Pay here: {payment_link}", so it is blank where the client could
    # not pay; {document_link} is the same page without that promise.
    document_link = invoice.payment_link_url or ""
    payment_link = document_link if takes_online_payment(profile, invoice) else ""

    replacements = {
        "{invoice_number}": invoice.invoice_number,
        "{quote_number}": invoice.invoice_number,
        "{document_type}": doc_type,
        "{document_type_lower}": doc_type.lower(),
        "{client_name}": invoice.client_name or "Client",
        "{client_business_name}": invoice.client_business or invoice.client_name or "Client",
        "{client_email}": invoice.client_email or "",
        "{total}": total_formatted,
        "{amount}": total_formatted,
        "{subtotal}": subtotal_formatted,
        "{amount_paid}": amount_paid_formatted,
        "{amount_due}": amount_due_formatted,
        "{payment_link}": payment_link,
        "{document_link}": document_link,
        "{payment_summary}": _payment_summary(invoice, profile, due_date_str),
        "{due_date}": due_date_str,
        "{issue_date}": issue_date_str,
        "{your_name}": profile.name or profile.business_name or "Invoice Machine",
        "{business_name}": profile.business_name or profile.name or "",
        "{line_items}": line_items_text,
    }

    # Single pass over the source template: a value that happens to contain a
    # placeholder (e.g. a client literally named "{total}") must not then be
    # expanded itself.
    result: list[str] = []
    index = 0
    while index < len(template):
        for placeholder, value in replacements.items():
            if template.startswith(placeholder, index):
                result.append(value)
                index += len(placeholder)
                break
        else:
            result.append(template[index])
            index += 1
    return "".join(result)


def expand_subject(template: str, invoice: "Invoice", profile: "BusinessProfile") -> str:
    """Expand a subject template onto one line.

    {line_items} can hold a multi-line description, and _sanitize_header refuses
    newlines because a caller-supplied one would inject headers.
    """
    return " ".join(expand_template(template, invoice, profile).split())


class EmailService:
    """Service for sending invoice emails via SMTP."""

    def __init__(self, profile: BusinessProfile):
        self.profile = profile

    def _get_smtp_password(self) -> str | None:
        """Decrypt the stored SMTP password, or None if none is set."""
        if not self.profile.smtp_password:
            return None
        try:
            return decrypt_credential(self.profile.smtp_password)
        except UnencryptedCredentialError:
            raise
        except ValueError as exc:
            raise ValueError(
                "Stored SMTP password could not be decrypted. Re-save it in settings."
            ) from exc

    def _validate_config(self) -> tuple[str, str]:
        """Validate SMTP configuration and return the checked (host, from_email)."""
        if not self.profile.smtp_enabled:
            raise ValueError("SMTP is not enabled. Configure SMTP settings first.")

        if not self.profile.smtp_host:
            raise ValueError("SMTP host is not configured.")

        if not self.profile.smtp_from_email:
            raise ValueError("SMTP from email is not configured.")

        return self.profile.smtp_host, self.profile.smtp_from_email

    def _send_email_sync(
        self,
        to_email: str,
        subject: str,
        body: str,
        attachment_path: Path | None = None,
        attachment_filename: str | None = None,
    ) -> list[str]:
        """Send one message synchronously; call it off the event loop.

        Returns the addresses the server refused. It raises when it refused them all.
        """
        host, profile_from_email = self._validate_config()

        to_email = sanitize_recipients(to_email)
        subject = _sanitize_header(subject, "Subject")

        msg = MIMEMultipart()
        from_name = _sanitize_header(self.profile.smtp_from_name or "", "From name")
        from_email = _sanitize_email(profile_from_email)
        # formataddr quotes/escapes the display name: an unescaped name containing
        # <> or a comma can forge extra addresses.
        msg["From"] = formataddr((from_name, from_email)) if from_name else from_email
        msg["To"] = to_email
        msg["Subject"] = subject
        # smtplib adds neither, and not every relay does. The domain is explicit
        # because make_msgid defaults to the container's hostname.
        msg["Date"] = formatdate(usegmt=True)
        msg["Message-ID"] = make_msgid(domain=from_email.rpartition("@")[2])

        msg.attach(MIMEText(body, "plain"))

        if attachment_path and attachment_path.exists():
            with open(attachment_path, "rb") as f:
                part = MIMEBase("application", "pdf")
                part.set_payload(f.read())
                encoders.encode_base64(part)
                filename = attachment_filename or attachment_path.name
                part.add_header(
                    "Content-Disposition",
                    f'attachment; filename="{filename}"',
                )
                msg.attach(part)

        use_tls = bool(self.profile.smtp_use_tls)
        port = self.profile.smtp_port or 587

        # SSRF guard before any outbound connection.
        _validate_smtp_target(host, port)

        smtp_password = self._get_smtp_password()

        implicit_tls = use_tls and port == 465
        server = (
            smtplib.SMTP_SSL(
                host,
                port,
                timeout=SMTP_SEND_TIMEOUT_SECONDS,
                context=ssl.create_default_context(),
            )
            if implicit_tls
            else smtplib.SMTP(host, port, timeout=SMTP_SEND_TIMEOUT_SECONDS)
        )
        server.data = partial(_send_data, server)
        try:
            if use_tls and not implicit_tls:
                # A verifying context: the smtplib default is CERT_NONE.
                server.starttls(context=ssl.create_default_context())
            if self.profile.smtp_username and smtp_password:
                server.login(self.profile.smtp_username, smtp_password)
            refused = server.send_message(msg)
            if refused:
                logger.warning("Mail server refused some recipients: %s", refused)
        finally:
            # Not `with`: its QUIT raises on a non-221 reply after the message was
            # accepted, and reporting that as a failure makes callers resend it.
            try:
                server.quit()
            except (smtplib.SMTPException, OSError):
                server.close()

        return list(refused or ())

    async def send_invoice(
        self,
        invoice: Invoice,
        recipient_email: str | None = None,
        subject: str | None = None,
        body: str | None = None,
    ) -> dict:
        """Send the invoice PDF by email, returning a success/error dict."""
        to_email = recipient_email or invoice.client_email
        if not to_email:
            return {
                "success": False,
                "error": "No recipient email. Provide recipient_email or set client email.",
            }

        if subject:
            email_subject = subject
        else:
            subject_template = self.profile.email_subject_template or DEFAULT_SUBJECT_TEMPLATE
            email_subject = expand_subject(subject_template, invoice, self.profile)

        if body:
            email_body = body
        else:
            body_template = self.profile.email_body_template or DEFAULT_BODY_TEMPLATE
            email_body = expand_template(body_template, invoice, self.profile)

        if not invoice.pdf_path:
            return {
                "success": False,
                "error": "Invoice PDF not generated. Generate PDF first.",
            }

        pdf_path = confined_file(settings.pdf_dir, Path(invoice.pdf_path).name)
        if pdf_path is None or not pdf_path.is_file():
            return {
                "success": False,
                "error": "Invoice PDF not found.",
            }

        try:
            safe_invoice_number = sanitize_filename_component(
                invoice.invoice_number, f"invoice-{invoice.id}"
            )
            refused = await run_in_threadpool(
                self._send_email_sync,
                to_email,
                email_subject,
                email_body,
                pdf_path,
                f"{safe_invoice_number}.pdf",
            )
            result = {
                "success": True,
                "recipient": to_email,
                "subject": email_subject,
                "invoice_number": invoice.invoice_number,
            }
            if refused:
                # Still a success: sending again would repeat it to those who got it.
                addresses = sanitize_recipients(to_email).split(", ")
                result["recipient"] = ", ".join(a for a in addresses if a not in refused)
                result["refused"] = refused
            return result
        except DeliveryUnknownError as e:
            return {"success": False, "error": str(e), "retry": False}
        except Exception as e:
            return {
                "success": False,
                "error": _delivery_error(e),
            }

    async def send_message(self, to_email: str, subject: str, body: str) -> None:
        """Send a plain message with nothing attached. Raises when it cannot be sent."""
        await run_in_threadpool(self._send_email_sync, to_email, subject, body)

    async def test_connection(self) -> dict:
        """Test the SMTP connection without sending an email."""
        try:
            host, _ = self._validate_config()

            smtp_password = self._get_smtp_password()

            def _test_sync():
                use_tls = bool(self.profile.smtp_use_tls)
                port = self.profile.smtp_port or 587

                # SSRF guard before any outbound connection.
                _validate_smtp_target(host, port)

                if use_tls and port == 465:
                    context = ssl.create_default_context()
                    with smtplib.SMTP_SSL(
                        host, port, timeout=SMTP_TEST_TIMEOUT_SECONDS, context=context
                    ) as server:
                        if self.profile.smtp_username and smtp_password:
                            server.login(self.profile.smtp_username, smtp_password)
                else:
                    with smtplib.SMTP(host, port, timeout=SMTP_TEST_TIMEOUT_SECONDS) as server:
                        if use_tls:
                            server.starttls(context=ssl.create_default_context())
                        if self.profile.smtp_username and smtp_password:
                            server.login(self.profile.smtp_username, smtp_password)

            await run_in_threadpool(_test_sync)
            return {
                "success": True,
                "message": f"Successfully connected to {self.profile.smtp_host}:{self.profile.smtp_port}",
            }
        except Exception as e:
            return {
                "success": False,
                "error": _delivery_error(e),
            }
