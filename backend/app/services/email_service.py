"""Outbound transactional email delivery with honest unconfigured fallback."""

import asyncio
import smtplib
from dataclasses import dataclass
from email.message import EmailMessage
from typing import Literal

import structlog

from app.core.config import get_settings

logger = structlog.get_logger(__name__)


@dataclass(frozen=True)
class EmailDeliveryResult:
    """Represents real email delivery outcome without ever faking delivery."""

    sent: bool
    provider: Literal["smtp", "none"]
    mode: Literal["smtp", "not_configured", "smtp_error"]
    message: str


def _send_via_smtp_sync(
    *,
    host: str,
    port: int,
    username: str,
    password: str,
    sender: str,
    use_tls: bool,
    recipient: str,
    subject: str,
    text_body: str,
) -> None:
    msg = EmailMessage()
    msg["Subject"] = subject
    msg["From"] = sender
    msg["To"] = recipient
    msg.set_content(text_body)

    with smtplib.SMTP(host, port, timeout=10) as server:
        if use_tls:
            server.starttls()
        if username:
            server.login(username, password)
        server.send_message(msg)


async def send_email(
    *,
    recipient: str,
    subject: str,
    text_body: str,
    purpose: str,
) -> EmailDeliveryResult:
    """Dispatch email via configured SMTP or report honestly that no provider is configured."""
    settings = get_settings()
    if not settings.email_configured:
        logger.info("email_delivery_skipped_unconfigured", purpose=purpose)
        return EmailDeliveryResult(
            sent=False,
            provider="none",
            mode="not_configured",
            message=(
                "No SMTP email provider is configured on this server; "
                "no verification email was sent."
            ),
        )

    try:
        await asyncio.to_thread(
            _send_via_smtp_sync,
            host=settings.SMTP_HOST.strip(),
            port=settings.SMTP_PORT,
            username=settings.SMTP_USERNAME,
            password=settings.SMTP_PASSWORD,
            sender=settings.SMTP_FROM_EMAIL,
            use_tls=settings.SMTP_USE_TLS,
            recipient=recipient,
            subject=subject,
            text_body=text_body,
        )
        logger.info("email_delivery_sent", purpose=purpose, provider="smtp")
        return EmailDeliveryResult(
            sent=True,
            provider="smtp",
            mode="smtp",
            message="Email dispatched via configured SMTP provider.",
        )
    except Exception as exc:
        logger.warning(
            "email_delivery_failed",
            purpose=purpose,
            error_type=type(exc).__name__,
        )
        return EmailDeliveryResult(
            sent=False,
            provider="smtp",
            mode="smtp_error",
            message="Email provider delivery failed temporarily.",
        )


async def send_company_verification_email(
    *,
    recipient: str,
    company_name: str,
    verification_token: str,
) -> EmailDeliveryResult:
    """Send company registration verification link without logging tokens or lying on failure."""
    settings = get_settings()
    base = settings.DASHBOARD_BASE_URL.rstrip("/")
    verify_url = f"{base}/verify-email?token={verification_token}"
    body = (
        f"Welcome to IntelliTriage.\n\n"
        f"Confirm your official work email to activate the workspace for '{company_name}':\n"
        f"{verify_url}\n\n"
        f"This link expires in {settings.EMAIL_VERIFICATION_EXPIRE_MINUTES // 60} hours.\n"
        f"If you did not request this registration, you can ignore this message.\n"
    )
    return await send_email(
        recipient=recipient,
        subject=f"Verify your IntelliTriage workspace for {company_name}",
        text_body=body,
        purpose="company_verification",
    )


async def send_password_reset_email(
    *,
    recipient: str,
    reset_token: str,
) -> EmailDeliveryResult:
    """Send password reset link via configured SMTP provider."""
    settings = get_settings()
    base = settings.DASHBOARD_BASE_URL.rstrip("/")
    reset_url = f"{base}/reset-password?token={reset_token}"
    body = (
        "You requested a password reset for your IntelliTriage account.\n\n"
        f"Use this single-use link to set a new password:\n{reset_url}\n\n"
        f"This link expires in {settings.PASSWORD_RESET_EXPIRE_MINUTES} minutes.\n"
        "If you did not request this reset, no changes have been made.\n"
    )
    return await send_email(
        recipient=recipient,
        subject="IntelliTriage Password Reset",
        text_body=body,
        purpose="password_reset",
    )


async def send_member_invitation_email(
    *,
    recipient: str,
    organization_name: str,
    inviter_name: str,
    role: str,
    invitation_token: str,
) -> EmailDeliveryResult:
    """Send organization team invitation link without logging tokens or faking delivery."""
    settings = get_settings()
    base = settings.DASHBOARD_BASE_URL.rstrip("/")
    invite_url = f"{base}/accept-invite?token={invitation_token}"
    hours = max(1, settings.INVITATION_EXPIRE_MINUTES // 60)
    body = (
        f"{inviter_name} invited you to join '{organization_name}' on IntelliTriage "
        f"with the '{role}' role.\n\n"
        f"Accept your single-use invitation using this link:\n{invite_url}\n\n"
        f"This invitation expires in {hours} hours.\n"
        "If you did not expect this invitation, you can safely ignore this email.\n"
    )
    return await send_email(
        recipient=recipient,
        subject=f"You are invited to join {organization_name} on IntelliTriage",
        text_body=body,
        purpose="organization_invitation",
    )
