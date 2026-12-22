"""Email/SMTP API endpoints."""

from fastapi import APIRouter, Depends, HTTPException, Request
from pydantic import BaseModel, Field
from sqlalchemy.ext.asyncio import AsyncSession

from invoice_machine.database import BusinessProfile, get_session
from invoice_machine.email import EmailService
from invoice_machine.rate_limit import limiter
from invoice_machine.service.email import send_invoice_email as send_invoice_email_service
from invoice_machine.service.profile import SMTPSettingsUpdate, apply_profile_updates
from invoice_machine.service.reminders import send_reminder_now

router = APIRouter(tags=["email"])


class SendEmailRequest(BaseModel):
    """Send invoice email request."""

    recipient_email: str | None = Field(None, max_length=255)
    subject: str | None = Field(None, max_length=500)
    body: str | None = Field(None, max_length=10000)


def _profile_to_smtp_settings(profile: BusinessProfile) -> dict:
    """Convert profile to SMTP settings response."""
    return {
        "smtp_enabled": bool(profile.smtp_enabled),
        "smtp_host": profile.smtp_host,
        "smtp_port": profile.smtp_port or 587,
        "smtp_username": profile.smtp_username,
        "smtp_password_set": bool(profile.smtp_password),
        "smtp_from_email": profile.smtp_from_email,
        "smtp_from_name": profile.smtp_from_name,
        "smtp_use_tls": bool(profile.smtp_use_tls) if profile.smtp_use_tls is not None else True,
    }


@router.get("/api/settings/smtp")
@limiter.limit("60/minute")
async def get_smtp_settings(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Get SMTP settings (password is masked)."""
    profile = await BusinessProfile.get_or_create(session)
    return _profile_to_smtp_settings(profile)


@router.put("/api/settings/smtp")
@limiter.limit("20/hour")
async def update_smtp_settings(
    request: Request,
    data: SMTPSettingsUpdate,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Update SMTP settings."""
    profile = await BusinessProfile.get_or_create(session)

    try:
        apply_profile_updates(profile, data.model_dump(exclude_unset=True))
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from None

    await session.commit()
    await session.refresh(profile)

    return _profile_to_smtp_settings(profile)


@router.post("/api/settings/smtp/test")
@limiter.limit("5/minute")  # Limit connection tests to prevent abuse
async def test_smtp_connection(
    request: Request,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Test SMTP connection."""
    profile = await BusinessProfile.get_or_create(session)
    email_service = EmailService(profile)

    result = await email_service.test_connection()
    if not result["success"]:
        raise HTTPException(status_code=400, detail=result.get("error", "Connection failed"))

    return result


@router.post("/api/invoices/{invoice_id}/send-email")
@limiter.limit("10/minute")  # Limit email sending to prevent spam abuse
async def send_invoice_email(
    request: Request,
    invoice_id: int,
    data: SendEmailRequest,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Send invoice via email.

    Delegates to the shared service so REST and MCP behave identically: the PDF is
    (re)generated when missing or stale, and a successful send transitions a draft
    to ``sent``.
    """
    result = await send_invoice_email_service(
        session,
        invoice_id,
        recipient_email=data.recipient_email,
        subject=data.subject,
        body=data.body,
    )

    return _sent_or_raise(result)


@router.post("/api/invoices/{invoice_id}/send-reminder")
@limiter.limit("10/minute")
async def send_invoice_reminder(
    request: Request,
    invoice_id: int,
    session: AsyncSession = Depends(get_session),
) -> dict:
    """Email a payment reminder for one invoice now, outside the reminder schedule."""
    return _sent_or_raise(await send_reminder_now(session, invoice_id))


def _sent_or_raise(result: dict) -> dict:
    """Pass a successful send through; map a failed one to 404 or 400."""
    if not result.get("success"):
        if result.get("not_found"):
            raise HTTPException(status_code=404, detail="Invoice not found")
        raise HTTPException(status_code=400, detail=result.get("error", "Failed to send email"))
    return result
