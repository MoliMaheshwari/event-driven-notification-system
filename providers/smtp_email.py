import smtplib
from email.message import EmailMessage

from providers.base import NotificationProvider
from config import settings


class SMTPEmailProvider(NotificationProvider):
    def send(self, user_id: str, payload: dict) -> None:
        if not all(
            [
                settings.SMTP_USERNAME,
                settings.SMTP_PASSWORD,
                settings.SMTP_FROM_EMAIL,
            ]
        ):
            raise RuntimeError("SMTP credentials not configured")

        msg = EmailMessage()
        msg["From"] = settings.SMTP_FROM_EMAIL
        msg["To"] = user_id 
        msg["Subject"] = payload.get("subject", "Notification")
        msg.set_content(payload.get("message", ""))

        with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT) as server:
            server.starttls()
            server.login(
                settings.SMTP_USERNAME,
                settings.SMTP_PASSWORD,
            )
            server.send_message(msg)
