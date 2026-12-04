import smtplib
from unittest.mock import MagicMock, patch

import pytest

from app.config import settings
from app.models.inbox import InAppNotification
from app.providers.base import (
    PermanentProviderError,
    ProviderRequest,
    ProviderTimeoutError,
    TransientProviderError,
    UnsupportedChannelError,
)
from app.providers.email import MockEmailProvider, SMTPEmailProvider
from app.providers.inapp import InAppProvider
from app.providers.push import PushProvider
from app.providers.router import ProviderCircuitBreaker, get_provider


def _req(channel: str = "email", recipient: str = "alice@example.com") -> ProviderRequest:
    return ProviderRequest(
        event_id=1,
        delivery_id=10,
        user_id="user-alice",
        channel=channel,
        recipient=recipient,
        event_type="welcome",
        payload={"subject": "Hello", "message": "World"},
        idempotency_key="notif-1-email",
        correlation_id="cid-1",
    )


def test_provider_router_and_unsupported_channel(monkeypatch):
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "mock")
    assert isinstance(get_provider("email"), MockEmailProvider)
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "smtp")
    assert isinstance(get_provider("email"), SMTPEmailProvider)
    assert isinstance(get_provider("inapp"), InAppProvider)
    assert isinstance(get_provider("push"), PushProvider)

    with pytest.raises(UnsupportedChannelError):
        get_provider("sms")


def test_push_provider_unsupported_by_default(monkeypatch):
    monkeypatch.setattr(settings, "PUSH_PROVIDER_ENABLED", False)
    with pytest.raises(UnsupportedChannelError):
        PushProvider().send(_req("push", "device-token"))

    monkeypatch.setattr(settings, "PUSH_PROVIDER_ENABLED", True)
    result = PushProvider().send(_req("push", "device-token"))
    assert result.provider_name == "push_mock"


def test_smtp_provider_error_classification(monkeypatch):
    monkeypatch.setattr(settings, "SMTP_USERNAME", "u")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", "p")
    monkeypatch.setattr(settings, "SMTP_FROM_EMAIL", "noreply@example.com")

    provider = SMTPEmailProvider()

    with pytest.raises(PermanentProviderError):
        provider.send(_req("email", "bad-address"))

    with patch("smtplib.SMTP", side_effect=TimeoutError("connect timed out")):
        with pytest.raises(ProviderTimeoutError):
            provider.send(_req())

    mock_smtp = MagicMock()
    mock_smtp.__enter__.return_value = mock_smtp
    mock_smtp.login.side_effect = smtplib.SMTPAuthenticationError(535, b"Bad credentials")
    with patch("smtplib.SMTP", return_value=mock_smtp):
        with pytest.raises(PermanentProviderError):
            provider.send(_req())

    mock_smtp.login.side_effect = None
    mock_smtp.send_message.side_effect = smtplib.SMTPResponseException(421, b"Try again later")
    with patch("smtplib.SMTP", return_value=mock_smtp):
        with pytest.raises(TransientProviderError):
            provider.send(_req())


def test_inapp_provider_is_idempotent(db_session):
    from app.models.delivery import NotificationDelivery
    from app.models.notification import NotificationEvent

    ev = NotificationEvent(
        user_id="user-alice",
        event_type="welcome",
        payload={"title": "Hi", "message": "Welcome"},
        channels=["inapp"],
        recipients={"inapp": "user-alice"},
        idempotency_key="k-inapp",
        request_hash="h",
    )
    db_session.add(ev)
    db_session.flush()
    deliv = NotificationDelivery(event_id=ev.id, channel="inapp", recipient="user-alice")
    db_session.add(deliv)
    db_session.commit()

    req = ProviderRequest(
        event_id=ev.id,
        delivery_id=deliv.id,
        user_id="user-alice",
        channel="inapp",
        recipient="user-alice",
        event_type="welcome",
        payload={"title": "Hi", "message": "Welcome"},
        idempotency_key="notif-1-inapp",
    )
    r1 = InAppProvider().send(req, db=db_session)
    r2 = InAppProvider().send(req, db=db_session)
    db_session.commit()

    assert r1.provider_message_id == r2.provider_message_id
    assert db_session.query(InAppNotification).count() == 1


def test_circuit_breaker_opens_and_resets(fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "CIRCUIT_BREAKER_FAILURE_THRESHOLD", 2)
    monkeypatch.setattr(settings, "CIRCUIT_BREAKER_RECOVERY_SECONDS", 30)

    cb = ProviderCircuitBreaker(redis_client=fake_redis)
    assert cb.is_open("email_smtp") is False
    assert cb.record_transient_failure("email_smtp") is False
    assert cb.record_transient_failure("email_smtp") is True
    assert cb.is_open("email_smtp") is True
    cb.record_success("email_smtp")
    assert cb.is_open("email_smtp") is False
