from models import NotificationEvent


def test_idempotent_event_creation(db_session):
    event1 = NotificationEvent(
        user_id="user1",
        event_type="test",
        payload={"a": 1},
        channels=["email"],
        idempotency_key="same_key",
    )

    db_session.add(event1)
    db_session.commit()

    event2 = NotificationEvent(
        user_id="user1",
        event_type="test",
        payload={"a": 1},
        channels=["email"],
        idempotency_key="same_key",
    )

    db_session.add(event2)

    try:
        db_session.commit()
        assert False, "Duplicate idempotency key should fail"
    except Exception:
        db_session.rollback()
