import pytest
from pydantic import ValidationError

from app.config import settings
from app.schemas.notification import NotificationCreateRequest


def test_valid_email_and_inapp_request():
    req = NotificationCreateRequest(
        event_type="order.confirmed",
        payload={"subject": "Order #12", "message": "Confirmed"},
        channels=["email", "inapp", "email"],
        recipients={"email": "alice@example.com"},
        idempotency_key="order-12-confirmed",
    )
    assert [c.value for c in req.channels] == ["email", "inapp"]
    assert req.recipients["email"] == "alice@example.com"


def test_rejects_unknown_channel():
    with pytest.raises(ValidationError):
        NotificationCreateRequest(
            event_type="order.confirmed",
            payload={"message": "hi"},
            channels=["sms"],
            idempotency_key="k1",
        )


def test_rejects_empty_event_type_or_idempotency_key():
    with pytest.raises(ValidationError):
        NotificationCreateRequest(
            event_type="   ",
            payload={"message": "hi"},
            channels=["inapp"],
            idempotency_key="k1",
        )
    with pytest.raises(ValidationError):
        NotificationCreateRequest(
            event_type="test",
            payload={"message": "hi"},
            channels=["inapp"],
            idempotency_key="   ",
        )


def test_rejects_invalid_email_recipient():
    with pytest.raises(ValidationError):
        NotificationCreateRequest(
            event_type="welcome",
            payload={"subject": "Hi", "message": "Welcome"},
            channels=["email"],
            recipients={"email": "not-an-email"},
            idempotency_key="k-email-bad",
        )


def test_rejects_oversized_payload(monkeypatch):
    monkeypatch.setattr(settings, "MAX_PAYLOAD_BYTES", 64)
    with pytest.raises(ValidationError):
        NotificationCreateRequest(
            event_type="welcome",
            payload={"title": "Hi", "message": "x" * 200},
            channels=["inapp"],
            idempotency_key="k-big",
        )


def test_rejects_excess_idempotency_key_length(monkeypatch):
    monkeypatch.setattr(settings, "MAX_IDEMPOTENCY_KEY_LENGTH", 10)
    with pytest.raises(ValidationError):
        NotificationCreateRequest(
            event_type="welcome",
            payload={"title": "Hi"},
            channels=["inapp"],
            idempotency_key="key-too-long-123",
        )


def test_request_body_size_limit_middleware(client, user_headers, monkeypatch):
    monkeypatch.setattr(settings, "MAX_REQUEST_BODY_BYTES", 128)
    resp = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "welcome",
            "payload": {"title": "Hi", "message": "x" * 500},
            "channels": ["inapp"],
            "idempotency_key": "k-413",
        },
    )
    assert resp.status_code == 413
    assert resp.json()["error"]["code"] == "PAYLOAD_TOO_LARGE"
