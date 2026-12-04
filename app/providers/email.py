from __future__ import annotations

import re
import smtplib
import socket
import time
import uuid
from email.message import EmailMessage
from typing import Any

from app.config import settings
from app.providers.base import (
    NotificationProvider,
    PermanentProviderError,
    ProviderRequest,
    ProviderResult,
    ProviderTimeoutError,
    TransientProviderError,
)

EMAIL_REGEX = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


def validate_email_recipient(recipient: str, provider_name: str) -> str:
    cleaned = (recipient or "").strip()
    if not cleaned or not EMAIL_REGEX.match(cleaned):
        raise PermanentProviderError(
            f"Invalid email recipient address: {recipient!r}",
            provider_name=provider_name,
        )
    return cleaned


class MockEmailProvider(NotificationProvider):
    """In-process mock email provider for local dev and automated tests."""

    provider_name = "email_mock"

    def send(self, request: ProviderRequest, db: Any = None) -> ProviderResult:
        start = time.monotonic()
        recipient = validate_email_recipient(request.recipient, self.provider_name)
        msg_id = f"mock-email-{request.delivery_id}-{uuid.uuid4().hex[:12]}"
        latency_ms = int((time.monotonic() - start) * 1000)
        return ProviderResult(
            provider_name=self.provider_name,
            provider_message_id=msg_id,
            latency_ms=latency_ms,
            metadata={"recipient": recipient},
        )


class SMTPEmailProvider(NotificationProvider):
    """Configurable SMTP email provider with timeouts and error classification."""

    provider_name = "email_smtp"

    def send(self, request: ProviderRequest, db: Any = None) -> ProviderResult:
        start = time.monotonic()
        recipient = validate_email_recipient(request.recipient, self.provider_name)

        if not all([settings.SMTP_USERNAME, settings.SMTP_PASSWORD, settings.SMTP_FROM_EMAIL]):
            raise PermanentProviderError(
                "SMTP credentials not configured",
                provider_name=self.provider_name,
            )

        msg = EmailMessage()
        msg["From"] = settings.SMTP_FROM_EMAIL
        msg["To"] = recipient
        msg["Subject"] = str(request.payload.get("subject") or f"Notification: {request.event_type}")
        msg_id = f"<{request.idempotency_key}.{request.delivery_id}@notification-service>"
        msg["Message-ID"] = msg_id
        msg["X-Idempotency-Key"] = request.idempotency_key
        if request.correlation_id:
            msg["X-Correlation-ID"] = request.correlation_id

        body = str(request.payload.get("message") or request.payload.get("body") or "")
        msg.set_content(body)

        try:
            with smtplib.SMTP(
                settings.SMTP_HOST,
                settings.SMTP_PORT,
                timeout=settings.SMTP_TIMEOUT_SECONDS,
            ) as server:
                if settings.SMTP_USE_TLS:
                    server.starttls()
                server.login(settings.SMTP_USERNAME or "", settings.SMTP_PASSWORD or "")
                server.send_message(msg)
        except (socket.timeout, TimeoutError) as exc:
            raise ProviderTimeoutError(
                f"SMTP connection/send timed out: {exc}",
                provider_name=self.provider_name,
            ) from exc
        except smtplib.SMTPAuthenticationError as exc:
            raise PermanentProviderError(
                f"SMTP authentication failed: {exc}",
                provider_name=self.provider_name,
                status_code=getattr(exc, "smtp_code", 535),
            ) from exc
        except (smtplib.SMTPRecipientsRefused, smtplib.SMTPSenderRefused) as exc:
            code = getattr(exc, "smtp_code", 550)
            if 400 <= code < 500:
                raise TransientProviderError(
                    f"SMTP transient refusal ({code}): {exc}",
                    provider_name=self.provider_name,
                    status_code=code,
                ) from exc
            raise PermanentProviderError(
                f"SMTP permanent refusal ({code}): {exc}",
                provider_name=self.provider_name,
                status_code=code,
            ) from exc
        except smtplib.SMTPResponseException as exc:
            err_text = (
                exc.smtp_error.decode("utf-8", errors="replace")
                if isinstance(exc.smtp_error, bytes)
                else str(exc.smtp_error)
            )
            if 400 <= exc.smtp_code < 500:
                raise TransientProviderError(
                    f"SMTP 4xx response ({exc.smtp_code}): {err_text}",
                    provider_name=self.provider_name,
                    status_code=exc.smtp_code,
                ) from exc
            raise PermanentProviderError(
                f"SMTP 5xx response ({exc.smtp_code}): {err_text}",
                provider_name=self.provider_name,
                status_code=exc.smtp_code,
            ) from exc
        except (smtplib.SMTPServerDisconnected, smtplib.SMTPConnectError, OSError) as exc:
            raise TransientProviderError(
                f"SMTP transport error: {exc}",
                provider_name=self.provider_name,
            ) from exc

        latency_ms = int((time.monotonic() - start) * 1000)
        return ProviderResult(
            provider_name=self.provider_name,
            provider_message_id=msg_id,
            latency_ms=latency_ms,
            metadata={"recipient": recipient},
        )
