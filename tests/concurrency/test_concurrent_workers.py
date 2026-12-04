import threading
from concurrent.futures import ThreadPoolExecutor

import app.database as db_module
from app.models.delivery import NotificationDelivery
from app.models.outbox import OutboxEvent
from app.services.delivery_service import claim_due_deliveries
from app.services.notification_service import create_notification_event
from app.services.outbox_service import claim_pending_outbox_events


def test_two_workers_cannot_claim_same_delivery(db_session):
    res = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="order.created",
        payload={"subject": "Hi", "message": "Order"},
        channels=["email"],
        recipients={"email": "alice@example.com"},
        idempotency_key="conc-claim-1",
    )
    event_id = res.event.id

    barrier = threading.Barrier(2)

    def _claim(worker_name: str) -> list[int]:
        session = db_module.SessionLocal()
        try:
            barrier.wait(timeout=5)
            return claim_due_deliveries(session, worker_id=worker_name, event_id=event_id)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_claim, "worker-1")
        f2 = pool.submit(_claim, "worker-2")
        c1 = f1.result()
        c2 = f2.result()

    assert sorted(c1 + c2) == [res.event.deliveries[0].id]
    assert len(c1) + len(c2) == 1


def test_concurrent_duplicate_requests_create_single_event(db_session):
    barrier = threading.Barrier(4)

    def _submit() -> int:
        session = db_module.SessionLocal()
        try:
            barrier.wait(timeout=5)
            created = create_notification_event(
                session,
                user_id="user-alice",
                event_type="order.created",
                payload={"subject": "Hi", "message": "Order"},
                channels=["email", "inapp"],
                recipients={"email": "alice@example.com"},
                idempotency_key="conc-idem-1",
            )
            return created.event.id
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=4) as pool:
        event_ids = [f.result() for f in [pool.submit(_submit) for _ in range(4)]]

    assert len(set(event_ids)) == 1
    assert db_session.query(NotificationDelivery).filter_by(event_id=event_ids[0]).count() == 2
    assert db_session.query(OutboxEvent).filter_by(notification_event_id=event_ids[0]).count() == 1


def test_two_dispatchers_cannot_claim_same_outbox_event(db_session):
    res = create_notification_event(
        db_session,
        user_id="user-alice",
        event_type="order.created",
        payload={"title": "Hi", "message": "Order"},
        channels=["inapp"],
        recipients={},
        idempotency_key="conc-outbox-1",
    )

    barrier = threading.Barrier(2)

    def _claim_outbox():
        session = db_module.SessionLocal()
        try:
            barrier.wait(timeout=5)
            return claim_pending_outbox_events(session, batch_size=10)
        finally:
            session.close()

    with ThreadPoolExecutor(max_workers=2) as pool:
        f1 = pool.submit(_claim_outbox)
        f2 = pool.submit(_claim_outbox)
        o1 = f1.result()
        o2 = f2.result()

    combined = o1 + o2
    assert len(combined) == 1
    assert combined[0][1] == res.event.id
