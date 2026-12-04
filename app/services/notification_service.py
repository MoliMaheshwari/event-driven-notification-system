from __future__ import annotations

import uuid
from dataclasses import dataclass
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, selectinload

from app.database import utc_now
from app.models.attempt import DeliveryAttempt
from app.models.audit import ManualRetryAudit
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, EventStatus, OutboxStatus
from app.models.notification import NotificationEvent
from app.models.outbox import OutboxEvent
from app.monitoring.logging import get_logger
from app.monitoring.metrics import NOTIFICATIONS_ACCEPTED
from app.services.idempotency_service import IdempotencyConflictError, compute_request_hash
from app.services.retry_service import aggregate_event_status

logger = get_logger(__name__)


class ResourceNotFoundError(Exception):
    """Raised when a requested entity does not exist."""


class AccessDeniedError(Exception):
    """Raised when a caller is not authorized to access or mutate a resource."""


class InvalidOperationError(Exception):
    """Raised when an operation cannot be applied in the current state."""


@dataclass(frozen=True)
class NotificationCreateResult:
    event: NotificationEvent
    created: bool


def _resolve_recipient(channel: str, user_id: str, recipients: dict[str, str]) -> str | None:
    if channel in recipients and recipients[channel]:
        return recipients[channel]
    if channel == "inapp":
        return user_id
    return None


def create_notification_event(
    db: Session,
    *,
    user_id: str,
    event_type: str,
    payload: dict[str, Any],
    channels: list[str],
    recipients: dict[str, str],
    idempotency_key: str,
    correlation_id: str | None = None,
) -> NotificationCreateResult:
    """Create a notification event, channel deliveries, and outbox event atomically."""
    deduped_channels = list(dict.fromkeys(ch.strip().lower() for ch in channels))
    request_hash = compute_request_hash(
        event_type=event_type,
        payload=payload,
        channels=deduped_channels,
        recipients=recipients,
    )

    existing = (
        db.query(NotificationEvent)
        .options(selectinload(NotificationEvent.deliveries))
        .filter(
            NotificationEvent.user_id == user_id,
            NotificationEvent.idempotency_key == idempotency_key,
        )
        .first()
    )
    if existing is not None:
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                "Idempotency key already used with a different request payload"
            )
        return NotificationCreateResult(event=existing, created=False)

    now = utc_now()
    event = NotificationEvent(
        user_id=user_id,
        event_type=event_type,
        payload=payload,
        channels=deduped_channels,
        recipients=recipients,
        idempotency_key=idempotency_key,
        request_hash=request_hash,
        status=EventStatus.PENDING,
        correlation_id=correlation_id,
        created_at=now,
        updated_at=now,
    )
    db.add(event)

    try:
        db.flush()
        for channel in deduped_channels:
            db.add(
                NotificationDelivery(
                    event_id=event.id,
                    channel=channel,
                    recipient=_resolve_recipient(channel, user_id, recipients),
                    status=DeliveryStatus.PENDING,
                    attempt_count=0,
                    created_at=now,
                    updated_at=now,
                )
            )
        db.add(
            OutboxEvent(
                notification_event_id=event.id,
                event_type="notification.accepted",
                status=OutboxStatus.PENDING,
                publish_attempts=0,
                created_at=now,
            )
        )
        db.commit()
    except IntegrityError:
        db.rollback()
        existing = (
            db.query(NotificationEvent)
            .options(selectinload(NotificationEvent.deliveries))
            .filter(
                NotificationEvent.user_id == user_id,
                NotificationEvent.idempotency_key == idempotency_key,
            )
            .one()
        )
        if existing.request_hash != request_hash:
            raise IdempotencyConflictError(
                "Idempotency key already used with a different request payload"
            )
        return NotificationCreateResult(event=existing, created=False)

    db.refresh(event)
    _ = event.deliveries
    NOTIFICATIONS_ACCEPTED.labels(event_type=event.event_type).inc()
    logger.info(
        "Notification event accepted",
        extra={
            "notification_id": event.id,
            "user_id": user_id,
            "correlation_id": correlation_id,
            "outcome": "ACCEPTED",
        },
    )
    return NotificationCreateResult(event=event, created=True)


def get_notification_event(
    db: Session,
    *,
    event_id: int,
    actor_user_id: str,
    actor_role: str,
) -> NotificationEvent:
    event = (
        db.query(NotificationEvent)
        .options(selectinload(NotificationEvent.deliveries))
        .filter(NotificationEvent.id == event_id)
        .first()
    )
    if event is None:
        raise ResourceNotFoundError(f"Notification {event_id} not found")
    if actor_role != "admin" and event.user_id != actor_user_id:
        raise AccessDeniedError("You do not have access to this notification")
    return event


def list_notification_events(
    db: Session,
    *,
    actor_user_id: str,
    actor_role: str,
    user_id_filter: str | None = None,
    status_filter: EventStatus | None = None,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[NotificationEvent], int]:
    query = db.query(NotificationEvent).options(selectinload(NotificationEvent.deliveries))
    if actor_role != "admin":
        query = query.filter(NotificationEvent.user_id == actor_user_id)
    elif user_id_filter:
        query = query.filter(NotificationEvent.user_id == user_id_filter)

    if status_filter is not None:
        query = query.filter(NotificationEvent.status == status_filter)

    total = query.count()
    items = (
        query.order_by(NotificationEvent.created_at.desc(), NotificationEvent.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return items, total


def list_delivery_attempts(
    db: Session,
    *,
    event_id: int,
    actor_user_id: str,
    actor_role: str,
) -> list[DeliveryAttempt]:
    _ = get_notification_event(
        db,
        event_id=event_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )
    return (
        db.query(DeliveryAttempt)
        .filter(DeliveryAttempt.event_id == event_id)
        .order_by(DeliveryAttempt.created_at.asc(), DeliveryAttempt.id.asc())
        .all()
    )


def manual_retry_notification(
    db: Session,
    *,
    event_id: int,
    actor_user_id: str,
    actor_role: str,
    reason: str | None = None,
    channels: list[str] | None = None,
) -> tuple[NotificationEvent, list[NotificationDelivery]]:
    """Controlled, audited manual retry for failed/dead-lettered/rate-limited deliveries."""
    event = get_notification_event(
        db,
        event_id=event_id,
        actor_user_id=actor_user_id,
        actor_role=actor_role,
    )

    eligible_statuses = {
        DeliveryStatus.FAILED,
        DeliveryStatus.DEAD_LETTERED,
        DeliveryStatus.RATE_LIMITED,
        DeliveryStatus.RETRYING,
    }
    target_channels = {c.strip().lower() for c in channels} if channels else None
    now = utc_now()
    retried_deliveries: list[NotificationDelivery] = []

    for delivery in event.deliveries:
        if target_channels is not None and delivery.channel not in target_channels:
            continue
        if delivery.status not in eligible_statuses:
            continue

        prev_status = delivery.status.value
        delivery.status = DeliveryStatus.PENDING
        delivery.next_retry_at = now
        delivery.lease_owner = None
        delivery.lease_expires_at = None
        delivery.updated_at = now
        retried_deliveries.append(delivery)

        db.add(
            ManualRetryAudit(
                event_id=event.id,
                delivery_id=delivery.id,
                actor_id=actor_user_id,
                actor_role=actor_role,
                reason=reason,
                previous_status=prev_status,
                new_status=DeliveryStatus.PENDING.value,
                created_at=now,
            )
        )

    if not retried_deliveries:
        raise InvalidOperationError(
            "No eligible failed, dead-lettered, retrying, or rate-limited deliveries to retry"
        )

    event.status = aggregate_event_status(event.deliveries)
    event.updated_at = now

    db.add(
        OutboxEvent(
            notification_event_id=event.id,
            event_type=f"notification.manual_retry.{uuid.uuid4().hex[:12]}",
            status=OutboxStatus.PENDING,
            publish_attempts=0,
            created_at=now,
        )
    )
    db.commit()
    db.refresh(event)
    _ = event.deliveries

    logger.info(
        "Manual retry scheduled",
        extra={
            "notification_id": event.id,
            "user_id": actor_user_id,
            "outcome": "MANUAL_RETRY_SCHEDULED",
            "context": {"channels": [d.channel for d in retried_deliveries]},
        },
    )
    return event, retried_deliveries
