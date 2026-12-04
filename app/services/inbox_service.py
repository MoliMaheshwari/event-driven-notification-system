from __future__ import annotations

from sqlalchemy.orm import Session

from app.database import utc_now
from app.models.inbox import InAppNotification
from app.services.notification_service import ResourceNotFoundError


def list_inbox_notifications(
    db: Session,
    *,
    user_id: str,
    unread_only: bool = False,
    limit: int = 20,
    offset: int = 0,
) -> tuple[list[InAppNotification], int, int]:
    query = db.query(InAppNotification).filter(InAppNotification.user_id == user_id)
    unread_count = (
        db.query(InAppNotification)
        .filter(
            InAppNotification.user_id == user_id,
            InAppNotification.is_read.is_(False),
        )
        .count()
    )
    if unread_only:
        query = query.filter(InAppNotification.is_read.is_(False))

    total = query.count()
    items = (
        query.order_by(InAppNotification.created_at.desc(), InAppNotification.id.desc())
        .offset(offset)
        .limit(limit)
        .all()
    )
    return items, total, unread_count


def mark_inbox_notification_read(
    db: Session,
    *,
    notification_id: int,
    user_id: str,
) -> InAppNotification:
    item = (
        db.query(InAppNotification)
        .filter(
            InAppNotification.id == notification_id,
            InAppNotification.user_id == user_id,
        )
        .first()
    )
    if item is None:
        raise ResourceNotFoundError(f"Inbox notification {notification_id} not found")

    if not item.is_read:
        item.is_read = True
        item.read_at = utc_now()
        db.commit()
        db.refresh(item)
    return item
