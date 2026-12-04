from __future__ import annotations

from datetime import timedelta
from typing import Callable

from sqlalchemy import and_, or_
from sqlalchemy.orm import Session

from app.config import settings
from app.database import session_scope, utc_now
from app.models.enums import OutboxStatus
from app.models.outbox import OutboxEvent
from app.monitoring.logging import get_logger
from app.monitoring.metrics import OUTBOX_DISPATCH_TOTAL
from app.services.retry_service import compute_backoff_seconds

logger = get_logger(__name__)


def _claimable_outbox_filter(now):
    return or_(
        and_(
            OutboxEvent.status == OutboxStatus.PENDING,
            or_(
                OutboxEvent.next_attempt_at.is_(None),
                OutboxEvent.next_attempt_at <= now,
            ),
        ),
        and_(
            OutboxEvent.status == OutboxStatus.PUBLISHING,
            OutboxEvent.lease_expires_at.isnot(None),
            OutboxEvent.lease_expires_at < now,
        ),
    )


def claim_pending_outbox_events(
    db: Session,
    *,
    batch_size: int | None = None,
    lease_seconds: int | None = None,
) -> list[tuple[int, int]]:
    """Claim pending or lease-expired outbox records and return (outbox_id, event_id) pairs."""
    limit = batch_size if batch_size is not None else settings.OUTBOX_BATCH_SIZE
    lease_ttl = lease_seconds if lease_seconds is not None else settings.OUTBOX_CLAIM_LEASE_SECONDS
    now = utc_now()
    lease_until = now + timedelta(seconds=lease_ttl)

    query = (
        db.query(OutboxEvent)
        .filter(_claimable_outbox_filter(now))
        .order_by(OutboxEvent.created_at.asc(), OutboxEvent.id.asc())
        .limit(limit)
    )

    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
    claimed: list[tuple[int, int]] = []

    if dialect == "postgresql":
        rows = query.with_for_update(skip_locked=True).all()
        for row in rows:
            row.status = OutboxStatus.PUBLISHING
            row.lease_expires_at = lease_until
            claimed.append((row.id, row.notification_event_id))
        db.commit()
        return claimed

    candidates = query.all()
    for candidate in candidates:
        updated = (
            db.query(OutboxEvent)
            .filter(
                OutboxEvent.id == candidate.id,
                _claimable_outbox_filter(now),
            )
            .update(
                {
                    OutboxEvent.status: OutboxStatus.PUBLISHING,
                    OutboxEvent.lease_expires_at: lease_until,
                },
                synchronize_session=False,
            )
        )
        if updated == 1:
            claimed.append((candidate.id, candidate.notification_event_id))
    db.commit()
    return claimed


def dispatch_outbox_batch(
    publish_fn: Callable[[int], None],
    *,
    batch_size: int | None = None,
) -> dict[str, int]:
    """Claim pending outbox events, publish to Celery, and persist publication state."""
    with session_scope() as db:
        claimed = claim_pending_outbox_events(db, batch_size=batch_size)

    published = 0
    retried = 0
    failed = 0

    for outbox_id, notification_event_id in claimed:
        try:
            publish_fn(notification_event_id)
            now = utc_now()
            with session_scope() as db:
                row = db.query(OutboxEvent).filter(OutboxEvent.id == outbox_id).first()
                if row is not None and row.status != OutboxStatus.PUBLISHED:
                    row.status = OutboxStatus.PUBLISHED
                    row.publish_attempts += 1
                    row.published_at = now
                    row.lease_expires_at = None
                    row.next_attempt_at = None
                    row.last_error = None
            published += 1
            OUTBOX_DISPATCH_TOTAL.labels(outcome="published").inc()
            logger.info(
                "Outbox event published",
                extra={
                    "outbox_id": outbox_id,
                    "notification_id": notification_event_id,
                    "outcome": "PUBLISHED",
                },
            )
        except Exception as exc:
            now = utc_now()
            with session_scope() as db:
                row = db.query(OutboxEvent).filter(OutboxEvent.id == outbox_id).first()
                if row is not None and row.status != OutboxStatus.PUBLISHED:
                    row.publish_attempts += 1
                    row.lease_expires_at = None
                    row.last_error = str(exc)[:1000]
                    if row.publish_attempts >= settings.OUTBOX_MAX_PUBLISH_ATTEMPTS:
                        row.status = OutboxStatus.FAILED
                        row.next_attempt_at = None
                        failed += 1
                        OUTBOX_DISPATCH_TOTAL.labels(outcome="failed").inc()
                    else:
                        delay = compute_backoff_seconds(
                            row.publish_attempts,
                            base_seconds=settings.OUTBOX_BASE_BACKOFF_SECONDS,
                            max_seconds=settings.OUTBOX_MAX_BACKOFF_SECONDS,
                        )
                        row.status = OutboxStatus.PENDING
                        row.next_attempt_at = now + timedelta(seconds=delay)
                        retried += 1
                        OUTBOX_DISPATCH_TOTAL.labels(outcome="retry").inc()
            logger.warning(
                "Outbox publication failed",
                extra={
                    "outbox_id": outbox_id,
                    "notification_id": notification_event_id,
                    "outcome": "PUBLISH_FAILED",
                    "error_category": "BROKER_UNAVAILABLE",
                    "context": {"error": str(exc)},
                },
            )

    return {"claimed": len(claimed), "published": published, "retried": retried, "failed": failed}


def recover_failed_outbox_events(db: Session, *, event_id: int | None = None) -> int:
    """Re-queue FAILED or stale PUBLISHING outbox rows for dispatch."""
    now = utc_now()
    query = db.query(OutboxEvent).filter(OutboxEvent.status == OutboxStatus.FAILED)
    if event_id is not None:
        query = query.filter(OutboxEvent.notification_event_id == event_id)
    count = query.update(
        {
            OutboxEvent.status: OutboxStatus.PENDING,
            OutboxEvent.next_attempt_at: now,
            OutboxEvent.lease_expires_at: None,
        },
        synchronize_session=False,
    )
    db.commit()
    return int(count or 0)
