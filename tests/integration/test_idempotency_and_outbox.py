from app.models.delivery import NotificationDelivery
from app.models.enums import OutboxStatus
from app.models.outbox import OutboxEvent
from app.services.outbox_service import dispatch_outbox_batch


def test_idempotency_same_and_conflicting_payloads_and_user_scoping(
    client, db_session, user_headers, other_user_headers
):
    body = {
        "event_type": "order.paid",
        "payload": {"subject": "Paid", "message": "Thanks"},
        "channels": ["email", "inapp"],
        "recipients": {"email": "alice@example.com"},
        "idempotency_key": "order-100",
    }

    r1 = client.post("/api/v1/notifications", headers=user_headers, json=body)
    assert r1.status_code == 202
    assert r1.json()["idempotent_replay"] is False
    event_id = r1.json()["event_id"]

    # Same user + same key + same payload -> original event returned, no duplicate deliveries/outbox
    r2 = client.post("/api/v1/notifications", headers=user_headers, json=body)
    assert r2.status_code == 202
    assert r2.json()["event_id"] == event_id
    assert r2.json()["idempotent_replay"] is True
    assert db_session.query(NotificationDelivery).filter_by(event_id=event_id).count() == 2
    assert db_session.query(OutboxEvent).filter_by(notification_event_id=event_id).count() == 1

    # Same user + same key + different payload -> 409 Conflict
    conflict_body = {**body, "payload": {"subject": "Paid", "message": "Changed"}}
    r3 = client.post("/api/v1/notifications", headers=user_headers, json=conflict_body)
    assert r3.status_code == 409

    # Different user + same key -> allowed independently
    r4 = client.post("/api/v1/notifications", headers=other_user_headers, json=body)
    assert r4.status_code == 202
    assert r4.json()["event_id"] != event_id


def test_outbox_publication_and_broker_outage_recovery(client, db_session, user_headers):
    resp = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "order.shipped",
            "payload": {"title": "Shipped", "message": "On the way"},
            "channels": ["inapp"],
            "idempotency_key": "ship-1",
        },
    )
    assert resp.status_code == 202
    event_id = resp.json()["event_id"]

    # Simulate Redis outage during first dispatch attempt
    def failing_publish(_eid: int):
        raise ConnectionError("Redis unavailable")

    res1 = dispatch_outbox_batch(failing_publish)
    assert res1 == {"claimed": 1, "published": 0, "retried": 1, "failed": 0}

    outbox = db_session.query(OutboxEvent).filter_by(notification_event_id=event_id).one()
    assert outbox.status == OutboxStatus.PENDING
    assert outbox.publish_attempts == 1
    assert outbox.next_attempt_at is not None

    # Force immediate eligibility and dispatch when Redis recovers
    from app.database import utc_now

    outbox.next_attempt_at = utc_now()
    db_session.commit()

    published_ids: list[int] = []
    res2 = dispatch_outbox_batch(lambda eid: published_ids.append(eid))
    assert res2 == {"claimed": 1, "published": 1, "retried": 0, "failed": 0}
    assert published_ids == [event_id]

    db_session.refresh(outbox)
    assert outbox.status == OutboxStatus.PUBLISHED
    assert outbox.published_at is not None
