from __future__ import annotations

import uuid
from datetime import timedelta

from app.config import settings
from app.database import session_scope, utc_now
from app.models.auth import RevokedToken
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, OutboxStatus
from app.models.outbox import OutboxEvent
from app.monitoring.logging import get_logger
from app.services.delivery_service import (
    process_event_deliveries,
    recover_and_process_due_deliveries,
)
from app.workers.celery_app import celery_app

logger = get_logger(__name__)


def _schedule_next_retry_if_needed(event_id: int) -> None:
    """Best-effort schedule of Celery ETA task for due retries; DB sweeper backs this up."""
    with session_scope() as db:
        next_retry = (
            db.query(NotificationDelivery.next_retry_at)
            .filter(
                NotificationDelivery.event_id == event_id,
                NotificationDelivery.status.in_(
                    [DeliveryStatus.RETRYING, DeliveryStatus.RATE_LIMITED]
                ),
                NotificationDelivery.next_retry_at.isnot(None),
            )
            .order_by(NotificationDelivery.next_retry_at.asc())
            .first()
        )
    if next_retry and next_retry[0] is not None:
        now = utc_now()
        target = next_retry[0]
        delay = max(1, int((target - now).total_seconds()) + 1)
        try:
            deliver_notification.apply_async(args=[event_id], countdown=delay)
        except Exception as exc:
            logger.warning(
                "Could not schedule retry ETA in Redis; sweeper will recover",
                extra={"notification_id": event_id, "context": {"error": str(exc)}},
            )


@celery_app.task(bind=True, name="tasks.deliver_notification")
def deliver_notification(self, event_id: int) -> list[str]:
    worker_id = f"celery-{getattr(self.request, 'id', None) or uuid.uuid4().hex[:10]}"
    statuses = process_event_deliveries(event_id, worker_id=worker_id)
    if any(s in {DeliveryStatus.RETRYING, DeliveryStatus.RATE_LIMITED} for s in statuses):
        _schedule_next_retry_if_needed(event_id)
    return [s.value for s in statuses if s is not None]


@celery_app.task(name="tasks.sweep_due_deliveries")
def sweep_due_deliveries() -> int:
    return recover_and_process_due_deliveries()


@celery_app.task(name="tasks.cleanup_old_records")
def cleanup_old_records(retention_days: int | None = None) -> dict[str, int]:
    days = retention_days if retention_days is not None else settings.RETENTION_DAYS
    now = utc_now()
    cutoff = now - timedelta(days=days)
    with session_scope() as db:
        expired_tokens = (
            db.query(RevokedToken)
            .filter(RevokedToken.expires_at < now)
            .delete(synchronize_session=False)
        )
        old_outbox = (
            db.query(OutboxEvent)
            .filter(
                OutboxEvent.status == OutboxStatus.PUBLISHED,
                OutboxEvent.published_at.isnot(None),
                OutboxEvent.published_at < cutoff,
            )
            .delete(synchronize_session=False)
        )
    return {
        "expired_tokens_deleted": int(expired_tokens or 0),
        "published_outbox_deleted": int(old_outbox or 0),
    }
