from config import settings
from providers.email import EmailProvider
from providers.smtp_email import SMTPEmailProvider
from providers.push import PushProvider
from providers.inapp import InAppProvider


def get_provider(channel: str):
    if channel == "email":
        if settings.EMAIL_PROVIDER == "smtp":
            return SMTPEmailProvider()
        return EmailProvider()

    if channel == "push":
        return PushProvider()

    if channel == "inapp":
        return InAppProvider()

    raise ValueError(f"Unknown channel: {channel}")
