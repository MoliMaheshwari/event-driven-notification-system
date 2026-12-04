from datetime import timedelta

from app.database import utc_now
from app.models.auth import RevokedToken
from app.models.enums import OutboxStatus
from app.models.outbox import OutboxEvent
from app.services.delivery_service import process_event_deliveries
from app.services.rate_limit_service import RateLimiter
from app.workers.delivery import cleanup_old_records


def test_health_metrics_and_stats_endpoints(client, fake_redis, user_headers, admin_headers, monkeypatch):
    assert client.get("/health/live").status_code == 200
    assert client.get("/health/live").json()["status"] == "alive"

    monkeypatch.setattr("app.api.health.check_redis_health", lambda: (True, "ok"))
    ready_ok = client.get("/health/ready")
    assert ready_ok.status_code == 200
    assert ready_ok.json()["status"] == "ready"
    assert ready_ok.json()["channels"]["push"] == "unsupported"

    monkeypatch.setattr("app.api.health.check_redis_health", lambda: (False, "connection refused"))
    ready_down = client.get("/health/ready")
    assert ready_down.status_code == 503
    assert ready_down.json()["status"] == "degraded"

    # Submit and process a notification, then verify stats + metrics
    resp = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "stats.test",
            "payload": {"subject": "Hi", "title": "Hi", "message": "Body"},
            "channels": ["email", "inapp"],
            "recipients": {"email": "alice@example.com"},
            "idempotency_key": "stats-1",
        },
    )
    event_id = resp.json()["event_id"]
    process_event_deliveries(event_id, rate_limiter=RateLimiter(redis_client=fake_redis))

    stats = client.get("/api/v1/stats", headers=admin_headers).json()
    assert stats["events_accepted"] == 1
    assert stats["events_completed"] == 1
    assert stats["successful"] == 2
    assert stats["per_channel_success_rate"]["email"] == 1.0

    latency = client.get("/api/v1/stats/latency", headers=admin_headers).json()
    assert latency["p50_latency_ms"] is not None
    assert latency["p95_latency_ms"] is not None
    assert latency["p99_latency_ms"] is not None

    metrics_resp = client.get("/metrics")
    assert metrics_resp.status_code == 200
    assert "notifications_accepted_total" in metrics_resp.text


def test_retention_cleanup_job(db_session):
    now = utc_now()
    db_session.add(
        RevokedToken(
            jti="expired-jti",
            expires_at=now - timedelta(hours=1),
            revoked_at=now - timedelta(hours=2),
        )
    )
    db_session.add(
        RevokedToken(
            jti="active-jti",
            expires_at=now + timedelta(hours=1),
            revoked_at=now,
        )
    )
    from app.services.notification_service import create_notification_event

    ev = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="cleanup.test",
        payload={"title": "Clean", "message": "Old"},
        channels=["inapp"],
        recipients={},
        idempotency_key="clean-1",
    ).event
    ob = db_session.query(OutboxEvent).filter_by(notification_event_id=ev.id).one()
    ob.status = OutboxStatus.PUBLISHED
    ob.published_at = now - timedelta(days=45)
    db_session.commit()

    res = cleanup_old_records(retention_days=30)
    assert res["expired_tokens_deleted"] == 1
    assert res["published_outbox_deleted"] == 1
    assert db_session.query(RevokedToken).count() == 1
