import time
import redis
from celery_app import celery_app
from config import settings
from db import SessionLocal
from models import (
    NotificationEvent,
    DeliveryAttempt,
    FailureType,
    EventStatus,
)
from providers.router import get_provider



redis_client = redis.Redis.from_url(
    settings.REDIS_URL,
    decode_responses=True,
)

RATE_LIMITS = {
    "email": 5,
    "push": 20,
    "inapp": 60,
}

WINDOW_SECONDS = 60


def is_rate_limited(user_id: str, channel: str) -> bool:
    """
    Redis-based per-user per-channel rate limiter.
    Uses atomic INCR with TTL.
    """
    limit = RATE_LIMITS.get(channel)
    if not limit:
        return False

    key = f"rate:{user_id}:{channel}"
    count = redis_client.incr(key)

    if count == 1:
        redis_client.expire(key, WINDOW_SECONDS)

    return count > limit



@celery_app.task(bind=True, max_retries=3, name="tasks.deliver_notification")
def deliver_notification(self, event_id: int):

    db = SessionLocal()

    try:
        event = db.query(NotificationEvent).get(event_id)
        if not event:
            return


        event.status = EventStatus.PROCESSING
        db.commit()

        for channel in event.channels:

           
            if is_rate_limited(event.user_id, channel):
                db.add(
                    DeliveryAttempt(
                        event_id=event.id,
                        channel=channel,
                        attempt_number=0,
                        success=False,
                        failure_type=FailureType.RATE_LIMITED,
                        failure_reason="Per-user per-channel rate limit exceeded",
                    )
                )
                db.commit()
                continue

           
            attempt_number = (
                db.query(DeliveryAttempt)
                .filter_by(event_id=event.id, channel=channel)
                .count()
                + 1
            )

           
            existing = (
                db.query(DeliveryAttempt)
                .filter_by(
                    event_id=event.id,
                    channel=channel,
                    attempt_number=attempt_number,
                )
                .first()
            )

            if existing:
                continue

            start_time = time.time()

            try:
                
                provider = get_provider(channel)
                provider.send(event.user_id, event.payload)


                latency_ms = int((time.time() - start_time) * 1000)

                db.add(
                    DeliveryAttempt(
                        event_id=event.id,
                        channel=channel,
                        attempt_number=attempt_number,
                        success=True,
                        latency_ms=latency_ms,
                    )
                )
                db.commit()

            except Exception as exc:
                latency_ms = int((time.time() - start_time) * 1000)

                db.add(
                    DeliveryAttempt(
                        event_id=event.id,
                        channel=channel,
                        attempt_number=attempt_number,
                        success=False,
                        failure_type=FailureType.PROVIDER_ERROR,
                        failure_reason=str(exc),
                        latency_ms=latency_ms,
                    )
                )
                db.commit()

       
                raise self.retry(
                    exc=exc,
                    countdown=2 ** attempt_number,
                )

   
        event.status = EventStatus.DONE
        db.commit()

    finally:
        db.close()
