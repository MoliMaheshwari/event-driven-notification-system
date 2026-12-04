from datetime import timedelta

from app.config import settings
from app.database import utc_now
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, EventStatus, FailureType, OutboxStatus
from app.models.inbox import InAppNotification
from app.models.notification import NotificationEvent
from app.models.outbox import OutboxEvent
from app.providers.base import (
    PermanentProviderError,
    ProviderRequest,
    ProviderResult,
    ProviderTimeoutError,
)
from app.providers.inapp import InAppProvider
from app.providers.router import ProviderCircuitBreaker
from app.services.delivery_service import (
    claim_due_deliveries,
    process_event_deliveries,
    recover_and_process_due_deliveries,
)
from app.services.notification_service import create_notification_event
from app.services.outbox_service import dispatch_outbox_batch
from app.services.rate_limit_service import RateLimiter


def test_failure_1_reclaim_abandoned_processing_delivery_after_worker_crash(
    db_session, fake_redis
):
    res = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="alert",
        payload={"subject": "Crash", "message": "Recover"},
        channels=["email"],
        recipients={"email": "alice@example.com"},
        idempotency_key="fail-1",
    )
    event_id = res.event.id

    # Worker 1 claims delivery and crashes before finishing
    claimed = claim_due_deliveries(db_session, worker_id="dead-worker", event_id=event_id)
    assert len(claimed) == 1

    # Simulate lease expiration
    deliv = db_session.query(NotificationDelivery).filter_by(id=claimed[0]).one()
    deliv.lease_expires_at = utc_now() - timedelta(seconds=5)
    db_session.commit()

    # Sweeper reclaims and completes it
    limiter = RateLimiter(redis_client=fake_redis)
    processed = recover_and_process_due_deliveries(worker_id="healthy-worker", rate_limiter=limiter)
    assert processed == 1

    db_session.refresh(deliv)
    assert deliv.status == DeliveryStatus.DELIVERED


def test_failure_2_crash_after_provider_success_before_recording_is_idempotent(
    db_session, fake_redis
):
    res = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="inbox.test",
        payload={"title": "Crash Safe", "message": "No duplicate inbox rows"},
        channels=["inapp"],
        recipients={"inapp": "user-alice"},
        idempotency_key="fail-2",
    )
    deliv = res.event.deliveries[0]

    # Simulate provider succeeding & persisting InAppNotification, then worker crashing before updating delivery
    InAppProvider().send(
        ProviderRequest(
            event_id=res.event.id,
            delivery_id=deliv.id,
            user_id="user-alice",
            channel="inapp",
            recipient="user-alice",
            event_type="inbox.test",
            payload={"title": "Crash Safe", "message": "No duplicate inbox rows"},
            idempotency_key=f"notif-{res.event.id}-inapp",
        ),
        db=db_session,
    )
    db_session.commit()

    limiter = RateLimiter(redis_client=fake_redis)
    statuses = process_event_deliveries(res.event.id, rate_limiter=limiter)
    assert statuses == [DeliveryStatus.DELIVERED]
    assert db_session.query(InAppNotification).filter_by(delivery_id=deliv.id).count() == 1


def test_failure_3_and_4_outbox_survives_redis_outage_and_dispatcher_crash(db_session, fake_redis):
    res = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="outbox.test",
        payload={"subject": "Outbox", "message": "Durable"},
        channels=["email"],
        recipients={"email": "alice@example.com"},
        idempotency_key="fail-3-4",
    )
    event_id = res.event.id

    # Scenario 3: Redis disconnected after DB commit
    out = dispatch_outbox_batch(lambda _id: (_ for _ in ()).throw(ConnectionError("Redis down")))
    assert out["retried"] == 1

    # Scenario 4: Simulate dispatcher crashed mid-PUBLISHING with expired lease
    ob = db_session.query(OutboxEvent).filter_by(notification_event_id=event_id).one()
    ob.status = OutboxStatus.PUBLISHING
    ob.lease_expires_at = utc_now() - timedelta(seconds=10)
    db_session.commit()

    published: list[int] = []
    out2 = dispatch_outbox_batch(lambda eid: published.append(eid))
    assert out2["published"] == 1
    assert published == [event_id]

    # Even if Celery runs duplicate delivery tasks, workers remain idempotent
    limiter = RateLimiter(redis_client=fake_redis)
    assert process_event_deliveries(event_id, rate_limiter=limiter) == [DeliveryStatus.DELIVERED]
    assert process_event_deliveries(event_id, rate_limiter=limiter) == []


def test_failure_5_and_6_timeout_retries_while_permanent_auth_failure_stops(
    db_session, fake_redis, monkeypatch
):
    limiter = RateLimiter(redis_client=fake_redis)

    # Scenario 5: Timeout -> RETRYING -> succeeds later
    timeout_mode = {"fail": True}

    class TimeoutEmail:
        provider_name = "email_smtp"

        def send(self, _req, db=None):
            if timeout_mode["fail"]:
                raise ProviderTimeoutError("SMTP timed out", provider_name="email_smtp")
            return ProviderResult(provider_name="email_smtp", provider_message_id="ok-1")

    monkeypatch.setattr("app.services.delivery_service.get_provider", lambda _c: TimeoutEmail())
    monkeypatch.setattr(settings, "DELIVERY_BASE_BACKOFF_SECONDS", 0.01)

    ev_timeout = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="timeout.test",
        payload={"subject": "T", "message": "M"},
        channels=["email"],
        recipients={"email": "alice@example.com"},
        idempotency_key="fail-5",
    ).event

    assert process_event_deliveries(ev_timeout.id, rate_limiter=limiter) == [DeliveryStatus.RETRYING]

    deliv = db_session.query(NotificationDelivery).filter_by(event_id=ev_timeout.id).one()
    deliv.next_retry_at = utc_now()
    db_session.commit()
    timeout_mode["fail"] = False

    assert recover_and_process_due_deliveries(rate_limiter=limiter) == 1
    db_session.refresh(deliv)
    assert deliv.status == DeliveryStatus.DELIVERED

    # Scenario 6: Permanent auth failure -> immediately FAILED (no retries)
    class AuthFailEmail:
        provider_name = "email_smtp"

        def send(self, _req, db=None):
            raise PermanentProviderError("535 Authentication failed", provider_name="email_smtp")

    monkeypatch.setattr("app.services.delivery_service.get_provider", lambda _c: AuthFailEmail())
    ev_perm = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="authfail.test",
        payload={"subject": "A", "message": "B"},
        channels=["email"],
        recipients={"email": "alice@example.com"},
        idempotency_key="fail-6",
    ).event

    assert process_event_deliveries(ev_perm.id, rate_limiter=limiter) == [DeliveryStatus.FAILED]
    db_session.refresh(ev_perm)
    assert ev_perm.status == EventStatus.FAILED


def test_failure_8_circuit_breaker_protects_against_prolonged_provider_outage(
    db_session, fake_redis, monkeypatch
):
    monkeypatch.setattr(settings, "CIRCUIT_BREAKER_FAILURE_THRESHOLD", 2)
    monkeypatch.setattr(settings, "CIRCUIT_BREAKER_RECOVERY_SECONDS", 60)

    calls = {"count": 0}

    class FailingProvider:
        provider_name = "email_outage"

        def send(self, _req, db=None):
            calls["count"] += 1
            raise ProviderTimeoutError("timeout", provider_name="email_outage")

    monkeypatch.setattr("app.services.delivery_service.get_provider", lambda _c: FailingProvider())

    limiter = RateLimiter(redis_client=fake_redis)
    cb = ProviderCircuitBreaker(redis_client=fake_redis)

    for idx in range(3):
        ev = create_notification_event(
            db_session,
            user_id="user-alice",
            event_type="cb.test",
            payload={"subject": "S", "message": "M"},
            channels=["email"],
            recipients={"email": "alice@example.com"},
            idempotency_key=f"cb-{idx}",
        ).event
        process_event_deliveries(ev.id, rate_limiter=limiter, circuit_breaker=cb)

    # First 2 events hit provider and trip circuit breaker; 3rd is short-circuited!
    assert calls["count"] == 2
    db_session.expire_all()
    last_ev = db_session.query(NotificationEvent).filter_by(idempotency_key="cb-2").one()
    last_deliv = db_session.query(NotificationDelivery).filter_by(event_id=last_ev.id).one()
    assert last_deliv.last_error_type == FailureType.CIRCUIT_OPEN
