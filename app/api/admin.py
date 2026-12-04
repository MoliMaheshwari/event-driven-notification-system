from __future__ import annotations

from fastapi import APIRouter, Depends, Query
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.audit import ManualRetryAudit
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, OutboxStatus
from app.models.outbox import OutboxEvent
from app.security import Principal, require_admin
from app.services.delivery_service import recover_and_process_due_deliveries
from app.services.outbox_service import recover_failed_outbox_events
from app.workers.celery_app import celery_app

router = APIRouter(prefix="/api/v1/admin", tags=["admin"])


@router.get("/dead-letters")
def list_dead_letters(
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    query = db.query(NotificationDelivery).filter(
        NotificationDelivery.status.in_(
            [DeliveryStatus.DEAD_LETTERED, DeliveryStatus.FAILED]
        )
    )
    total = query.count()
    rows = (
        query.order_by(NotificationDelivery.updated_at.desc(), NotificationDelivery.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return {
        "total": total,
        "items": [
            {
                "delivery_id": d.id,
                "event_id": d.event_id,
                "channel": d.channel,
                "recipient": d.recipient,
                "status": d.status.value,
                "attempt_count": d.attempt_count,
                "last_error_type": d.last_error_type.value if d.last_error_type else None,
                "last_error_reason": d.last_error_reason,
                "updated_at": d.updated_at,
            }
            for d in rows
        ],
    }


@router.get("/outbox")
def list_outbox_events(
    status_filter: OutboxStatus | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    query = db.query(OutboxEvent)
    if status_filter is not None:
        query = query.filter(OutboxEvent.status == status_filter)
    rows = (
        query.order_by(OutboxEvent.created_at.desc(), OutboxEvent.id.desc())
        .limit(limit)
        .all()
    )
    return {
        "items": [
            {
                "id": o.id,
                "notification_event_id": o.notification_event_id,
                "event_type": o.event_type,
                "status": o.status.value,
                "publish_attempts": o.publish_attempts,
                "last_error": o.last_error,
                "created_at": o.created_at,
                "published_at": o.published_at,
            }
            for o in rows
        ]
    }


@router.post("/outbox/recover")
def recover_outbox(
    event_id: int | None = Query(default=None),
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    count = recover_failed_outbox_events(db, event_id=event_id)
    return {"recovered_outbox_events": count}


@router.post("/deliveries/recover-stuck")
def recover_stuck_deliveries(
    _admin: Principal = Depends(require_admin),
):
    processed = recover_and_process_due_deliveries()
    return {"processed_due_or_expired": processed}


@router.get("/audits")
def list_manual_retry_audits(
    event_id: int | None = Query(default=None),
    limit: int = Query(default=50, ge=1, le=200),
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    query = db.query(ManualRetryAudit)
    if event_id is not None:
        query = query.filter(ManualRetryAudit.event_id == event_id)
    rows = query.order_by(ManualRetryAudit.created_at.desc()).limit(limit).all()
    return {
        "items": [
            {
                "id": a.id,
                "event_id": a.event_id,
                "delivery_id": a.delivery_id,
                "actor_id": a.actor_id,
                "actor_role": a.actor_role,
                "reason": a.reason,
                "previous_status": a.previous_status,
                "new_status": a.new_status,
                "created_at": a.created_at,
            }
            for a in rows
        ]
    }


@router.get("/workers/health")
def worker_health(_admin: Principal = Depends(require_admin)):
    try:
        inspect = celery_app.control.inspect(timeout=1.5)
        ping = inspect.ping() or {}
        return {"healthy": bool(ping), "workers": list(ping.keys())}
    except Exception as exc:
        return {"healthy": False, "workers": [], "error": str(exc)}
