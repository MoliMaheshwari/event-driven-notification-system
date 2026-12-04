from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.schemas.inbox import InAppNotificationResponse, InboxListResponse
from app.security import Principal, get_current_principal
from app.services.inbox_service import (
    list_inbox_notifications,
    mark_inbox_notification_read,
)
from app.services.notification_service import ResourceNotFoundError

router = APIRouter(prefix="/api/v1/inbox", tags=["inbox"])


@router.get("", response_model=InboxListResponse)
def get_inbox(
    unread_only: bool = Query(default=False),
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
):
    items, total, unread_count = list_inbox_notifications(
        db,
        user_id=principal.user_id,
        unread_only=unread_only,
        limit=limit,
        offset=offset,
    )
    return InboxListResponse(
        items=[InAppNotificationResponse.model_validate(item) for item in items],
        total=total,
        unread_count=unread_count,
        limit=limit,
        offset=offset,
    )


@router.post("/{notification_id}/read", response_model=InAppNotificationResponse)
def mark_read(
    notification_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
):
    try:
        item = mark_inbox_notification_read(
            db,
            notification_id=notification_id,
            user_id=principal.user_id,
        )
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc

    return InAppNotificationResponse.model_validate(item)
