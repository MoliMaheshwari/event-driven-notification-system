from __future__ import annotations

from typing import Any

from sqlalchemy import func
from sqlalchemy.orm import Session

from app.database import utc_now
from app.models.attempt import DeliveryAttempt
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, EventStatus, OutboxStatus
from app.models.notification import NotificationEvent
from app.models.outbox import OutboxEvent


def _percentile(sorted_vals: list[int], pct: float) -> int | None:
    if not sorted_vals:
        return None
    if len(sorted_vals) == 1:
        return sorted_vals[0]
    idx = (len(sorted_vals) - 1) * pct
    low = int(idx)
    high = min(low + 1, len(sorted_vals) - 1)
    frac = idx - low
    return int(round(sorted_vals[low] + (sorted_vals[high] - sorted_vals[low]) * frac))


def get_delivery_stats(db: Session) -> dict[str, Any]:
    total_attempts = db.query(func.count(DeliveryAttempt.id)).scalar() or 0
    successful_attempts = (
        db.query(func.count(DeliveryAttempt.id))
        .filter(DeliveryAttempt.success.is_(True))
        .scalar()
        or 0
    )
    failed_attempts = total_attempts - successful_attempts
    retries = (
        db.query(func.count(DeliveryAttempt.id))
        .filter(DeliveryAttempt.attempt_number > 1)
        .scalar()
        or 0
    )

    event_rows = (
        db.query(NotificationEvent.status, func.count(NotificationEvent.id))
        .group_by(NotificationEvent.status)
        .all()
    )
    events_by_status = {status.value: count for status, count in event_rows}

    channel_rows = (
        db.query(
            NotificationDelivery.channel,
            NotificationDelivery.status,
            func.count(NotificationDelivery.id),
        )
        .group_by(NotificationDelivery.channel, NotificationDelivery.status)
        .all()
    )
    channel_totals: dict[str, dict[str, int]] = {}
    for channel, status, count in channel_rows:
        bucket = channel_totals.setdefault(channel, {"total": 0, "delivered": 0, "failed": 0})
        bucket["total"] += count
        if status == DeliveryStatus.DELIVERED:
            bucket["delivered"] += count
        elif status in {DeliveryStatus.FAILED, DeliveryStatus.DEAD_LETTERED}:
            bucket["failed"] += count

    per_channel_success_rate: dict[str, float] = {}
    for channel, counts in channel_totals.items():
        terminal = counts["delivered"] + counts["failed"]
        per_channel_success_rate[channel] = (
            round(counts["delivered"] / terminal, 4) if terminal > 0 else 0.0
        )

    pending_deliveries = (
        db.query(func.count(NotificationDelivery.id))
        .filter(
            NotificationDelivery.status.in_(
                [
                    DeliveryStatus.PENDING,
                    DeliveryStatus.PROCESSING,
                    DeliveryStatus.RETRYING,
                    DeliveryStatus.RATE_LIMITED,
                ]
            )
        )
        .scalar()
        or 0
    )
    dead_lettered_deliveries = (
        db.query(func.count(NotificationDelivery.id))
        .filter(NotificationDelivery.status == DeliveryStatus.DEAD_LETTERED)
        .scalar()
        or 0
    )
    oldest_pending = (
        db.query(func.min(NotificationDelivery.created_at))
        .filter(
            NotificationDelivery.status.in_(
                [
                    DeliveryStatus.PENDING,
                    DeliveryStatus.RETRYING,
                    DeliveryStatus.RATE_LIMITED,
                ]
            )
        )
        .scalar()
    )
    oldest_pending_age_seconds: int | None = None
    if oldest_pending is not None:
        now = utc_now()
        if oldest_pending.tzinfo is None:
            from datetime import timezone

            oldest_pending = oldest_pending.replace(tzinfo=timezone.utc)
        oldest_pending_age_seconds = max(0, int((now - oldest_pending).total_seconds()))

    outbox_pending = (
        db.query(func.count(OutboxEvent.id))
        .filter(OutboxEvent.status.in_([OutboxStatus.PENDING, OutboxStatus.PUBLISHING]))
        .scalar()
        or 0
    )
    outbox_failed = (
        db.query(func.count(OutboxEvent.id))
        .filter(OutboxEvent.status == OutboxStatus.FAILED)
        .scalar()
        or 0
    )

    return {
        "total_attempts": total_attempts,
        "successful": successful_attempts,
        "failed": failed_attempts,
        "retries": retries,
        "events_accepted": sum(events_by_status.values()),
        "events_completed": events_by_status.get(EventStatus.COMPLETED.value, 0),
        "events_by_status": events_by_status,
        "per_channel_success_rate": per_channel_success_rate,
        "backlog": {
            "pending_deliveries": pending_deliveries,
            "dead_lettered_deliveries": dead_lettered_deliveries,
            "oldest_pending_age_seconds": oldest_pending_age_seconds,
            "outbox_pending": outbox_pending,
            "outbox_failed": outbox_failed,
        },
    }


def get_failure_breakdown(db: Session) -> dict[str, int]:
    rows = (
        db.query(
            DeliveryAttempt.failure_type,
            func.count(DeliveryAttempt.id),
        )
        .filter(DeliveryAttempt.failure_type.isnot(None))
        .group_by(DeliveryAttempt.failure_type)
        .all()
    )
    return {
        failure_type.value: count
        for failure_type, count in rows
        if failure_type is not None
    }


def get_latency_stats(db: Session) -> dict[str, int | None]:
    latencies = [
        int(row[0])
        for row in (
            db.query(DeliveryAttempt.latency_ms)
            .filter(DeliveryAttempt.latency_ms.isnot(None))
            .order_by(DeliveryAttempt.latency_ms.asc())
            .all()
        )
    ]
    if not latencies:
        return {
            "avg_latency_ms": None,
            "p50_latency_ms": None,
            "p95_latency_ms": None,
            "p99_latency_ms": None,
            "max_latency_ms": None,
        }

    return {
        "avg_latency_ms": int(round(sum(latencies) / len(latencies))),
        "p50_latency_ms": _percentile(latencies, 0.50),
        "p95_latency_ms": _percentile(latencies, 0.95),
        "p99_latency_ms": _percentile(latencies, 0.99),
        "max_latency_ms": latencies[-1],
    }
