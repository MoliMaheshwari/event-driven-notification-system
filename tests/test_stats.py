from models import NotificationEvent, DeliveryAttempt
from stats_service import get_delivery_stats

def test_stats_aggregation(db_session):
  
    event = NotificationEvent(
        user_id="user_1",
        event_type="test_event",
        payload={},
        channels=["email"],
        status="DONE",
        idempotency_key="test_key",
    )
    db_session.add(event)
    db_session.commit()

    
    attempt = DeliveryAttempt(
        event_id=event.id,
        channel="email",
        attempt_number=1,
        success=True,
        latency_ms=40,
    )
    db_session.add(attempt)
    db_session.commit()

   
    stats = get_delivery_stats()

    assert stats["successful"] == 1
