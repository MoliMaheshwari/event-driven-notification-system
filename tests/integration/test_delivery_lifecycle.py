from app.config import settings
from app.database import utc_now
from app.models.attempt import DeliveryAttempt
from app.models.audit import ManualRetryAudit
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, EventStatus, FailureType
from app.providers.base import ProviderRequest, ProviderResult, ProviderTimeoutError
from app.services.delivery_service import (
    process_event_deliveries,
    recover_and_process_due_deliveries,
)
from app.services.rate_limit_service import RateLimiter


def test_per_channel_retry_does_not_resend_completed_channels(
    client, db_session, user_headers, fake_redis, monkeypatch
):
    send_calls: list[str] = []

    class FlakyEmailProvider:
        provider_name = "email_flaky"
        attempts = 0

        def send(self, request: ProviderRequest, db=None):
            FlakyEmailProvider.attempts += 1
            send_calls.append(f"email:{FlakyEmailProvider.attempts}")
            if FlakyEmailProvider.attempts == 1:
                raise ProviderTimeoutError("timeout", provider_name="email_flaky")
            return ProviderResult(provider_name="email_flaky", provider_message_id="msg-1")

    from app.providers.inapp import InAppProvider

    real_inapp = InAppProvider()

    class SpyInAppProvider:
        provider_name = "inapp_db"

        def send(self, request: ProviderRequest, db=None):
            send_calls.append("inapp")
            return real_inapp.send(request, db=db)

    def _fake_router(channel: str):
        return FlakyEmailProvider() if channel == "email" else SpyInAppProvider()

    monkeypatch.setattr("app.services.delivery_service.get_provider", _fake_router)
    monkeypatch.setattr(settings, "DELIVERY_BASE_BACKOFF_SECONDS", 0.01)

    resp = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "welcome",
            "payload": {"subject": "Welcome", "title": "Welcome", "message": "Hello!"},
            "channels": ["email", "inapp"],
            "recipients": {"email": "alice@example.com"},
            "idempotency_key": "welcome-1",
        },
    )
    event_id = resp.json()["event_id"]

    limiter = RateLimiter(redis_client=fake_redis)
    process_event_deliveries(event_id, rate_limiter=limiter)

    # First pass: inapp delivered, email retrying -> event still PROCESSING
    detail1 = client.get(f"/api/v1/notifications/{event_id}", headers=user_headers).json()
    assert detail1["status"] == EventStatus.PROCESSING.value
    statuses1 = {d["channel"]: d["status"] for d in detail1["deliveries"]}
    assert statuses1 == {"email": "RETRYING", "inapp": "DELIVERED"}

    # Make retry immediately due and run sweeper
    email_deliv = (
        db_session.query(NotificationDelivery)
        .filter_by(event_id=event_id, channel="email")
        .one()
    )
    email_deliv.next_retry_at = utc_now()
    db_session.commit()

    recover_and_process_due_deliveries(rate_limiter=limiter)

    detail2 = client.get(f"/api/v1/notifications/{event_id}", headers=user_headers).json()
    assert detail2["status"] == EventStatus.COMPLETED.value
    assert send_calls == ["email:1", "inapp", "email:2"]  # inapp was NOT sent again!

    # In-app notification appears in inbox and can be marked read
    inbox = client.get("/api/v1/inbox", headers=user_headers).json()
    assert inbox["total"] == 1
    assert inbox["unread_count"] == 1
    inbox_id = inbox["items"][0]["id"]

    read_resp = client.post(f"/api/v1/inbox/{inbox_id}/read", headers=user_headers)
    assert read_resp.status_code == 200
    assert read_resp.json()["is_read"] is True


def test_dead_letter_and_audited_manual_retry(
    client, db_session, user_headers, admin_headers, fake_redis, monkeypatch
):
    should_fail = {"flag": True}

    class ControllableEmailProvider:
        provider_name = "email_test"

        def send(self, request: ProviderRequest, db=None):
            if should_fail["flag"]:
                raise ProviderTimeoutError("down", provider_name="email_test")
            return ProviderResult(provider_name="email_test", provider_message_id="recovered-1")

    monkeypatch.setattr("app.services.delivery_service.get_provider", lambda _c: ControllableEmailProvider())
    monkeypatch.setattr(settings, "DELIVERY_MAX_RETRIES", 1)
    monkeypatch.setattr(settings, "DELIVERY_BASE_BACKOFF_SECONDS", 0.01)
    monkeypatch.setattr(settings, "CIRCUIT_BREAKER_FAILURE_THRESHOLD", 50)

    resp = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "alert",
            "payload": {"subject": "Alert", "message": "Check"},
            "channels": ["email"],
            "recipients": {"email": "alice@example.com"},
            "idempotency_key": "dlq-1",
        },
    )
    event_id = resp.json()["event_id"]
    limiter = RateLimiter(redis_client=fake_redis)

    process_event_deliveries(event_id, rate_limiter=limiter)
    email_deliv = db_session.query(NotificationDelivery).filter_by(event_id=event_id).one()
    email_deliv.next_retry_at = utc_now()
    db_session.commit()

    recover_and_process_due_deliveries(rate_limiter=limiter)
    db_session.refresh(email_deliv)
    assert email_deliv.status == DeliveryStatus.DEAD_LETTERED

    dlq = client.get("/api/v1/admin/dead-letters", headers=admin_headers).json()
    assert dlq["total"] == 1
    assert dlq["items"][0]["event_id"] == event_id

    # Recover provider and trigger manual retry
    should_fail["flag"] = False
    retry_resp = client.post(
        f"/api/v1/notifications/{event_id}/retry",
        headers=user_headers,
        json={"reason": "Provider outage resolved"},
    )
    assert retry_resp.status_code == 200
    assert retry_resp.json()["retried_channels"] == ["email"]
    assert db_session.query(ManualRetryAudit).filter_by(event_id=event_id).count() == 1

    process_event_deliveries(event_id, rate_limiter=limiter)
    detail = client.get(f"/api/v1/notifications/{event_id}", headers=user_headers).json()
    assert detail["status"] == EventStatus.COMPLETED.value

    attempts = client.get(f"/api/v1/notifications/{event_id}/attempts", headers=user_headers).json()
    assert len(attempts) == 3
    assert attempts[-1]["success"] is True


def test_delivery_rate_limit_defers_instead_of_permanent_failure(
    client, db_session, user_headers, fake_redis, monkeypatch
):
    monkeypatch.setattr(settings, "RATE_LIMIT_EMAIL_PER_USER", 1)
    monkeypatch.setattr(settings, "RATE_LIMIT_RETRY_DELAY_SECONDS", 1)

    limiter = RateLimiter(redis_client=fake_redis)

    r1 = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "ping",
            "payload": {"subject": "1", "message": "one"},
            "channels": ["email"],
            "recipients": {"email": "alice@example.com"},
            "idempotency_key": "rl-1",
        },
    ).json()["event_id"]
    r2 = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "ping",
            "payload": {"subject": "2", "message": "two"},
            "channels": ["email"],
            "recipients": {"email": "alice@example.com"},
            "idempotency_key": "rl-2",
        },
    ).json()["event_id"]

    assert process_event_deliveries(r1, rate_limiter=limiter) == [DeliveryStatus.DELIVERED]
    assert process_event_deliveries(r2, rate_limiter=limiter) == [DeliveryStatus.RATE_LIMITED]

    attempt = db_session.query(DeliveryAttempt).filter_by(event_id=r2).one()
    assert attempt.failure_type == FailureType.RATE_LIMITED
