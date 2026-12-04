from __future__ import annotations

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.orm import Session

from app.database import get_db
from app.models.enums import EventStatus
from app.monitoring.logging import correlation_id_ctx
from app.schemas.notification import (
    DeliveryAttemptResponse,
    ManualRetryRequest,
    ManualRetryResponse,
    NotificationAcceptedResponse,
    NotificationCreateRequest,
    NotificationDetailResponse,
    NotificationListResponse,
)
from app.security import Principal, get_current_principal
from app.services.idempotency_service import IdempotencyConflictError
from app.services.notification_service import (
    AccessDeniedError,
    InvalidOperationError,
    ResourceNotFoundError,
    create_notification_event,
    get_notification_event,
    list_delivery_attempts,
    list_notification_events,
    manual_retry_notification,
)
from app.services.rate_limit_service import RateLimiter

router = APIRouter(prefix="/api/v1/notifications", tags=["notifications"])


def get_rate_limiter() -> RateLimiter:
    return RateLimiter()


@router.post("", status_code=status.HTTP_202_ACCEPTED, response_model=NotificationAcceptedResponse)
def submit_notification(
    data: NotificationCreateRequest,
    request: Request,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
    rate_limiter: RateLimiter = Depends(get_rate_limiter),
):
    effective_user_id = principal.user_id
    if data.target_user_id is not None and data.target_user_id != principal.user_id:
        if principal.role != "admin":
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Only administrators can submit notifications on behalf of another user",
            )
        effective_user_id = data.target_user_id

    rl = rate_limiter.check_ingest_limit(effective_user_id)
    if not rl.allowed:
        raise HTTPException(
            status_code=status.HTTP_429_TOO_MANY_REQUESTS,
            detail="API ingestion rate limit exceeded",
            headers={"Retry-After": str(rl.retry_after_seconds)},
        )

    cid = getattr(request.state, "correlation_id", None) or correlation_id_ctx.get()
    try:
        result = create_notification_event(
            db,
            user_id=effective_user_id,
            event_type=data.event_type,
            payload=data.payload,
            channels=[c.value for c in data.channels],
            recipients=data.recipients,
            idempotency_key=data.idempotency_key,
            correlation_id=cid,
        )
    except IdempotencyConflictError as exc:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=str(exc),
        ) from exc

    return NotificationAcceptedResponse(
        event_id=result.event.id,
        status=result.event.status,
        idempotent_replay=not result.created,
        channels=list(result.event.channels),
        correlation_id=result.event.correlation_id,
    )


@router.get("", response_model=NotificationListResponse)
def list_notifications(
    limit: int = Query(default=20, ge=1, le=100),
    offset: int = Query(default=0, ge=0),
    status_filter: EventStatus | None = Query(default=None, alias="status"),
    user_id: str | None = Query(default=None),
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
):
    if user_id is not None and user_id != principal.user_id and principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Cannot query notifications belonging to another user",
        )

    items, total = list_notification_events(
        db,
        actor_user_id=principal.user_id,
        actor_role=principal.role,
        user_id_filter=user_id,
        status_filter=status_filter,
        limit=limit,
        offset=offset,
    )
    return NotificationListResponse(
        items=[NotificationDetailResponse.model_validate(item) for item in items],
        total=total,
        limit=limit,
        offset=offset,
    )


@router.get("/{event_id}", response_model=NotificationDetailResponse)
def get_notification_status(
    event_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
):
    try:
        event = get_notification_event(
            db,
            event_id=event_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    return NotificationDetailResponse.model_validate(event)


@router.get("/{event_id}/attempts", response_model=list[DeliveryAttemptResponse])
def get_notification_attempts(
    event_id: int,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
):
    try:
        attempts = list_delivery_attempts(
            db,
            event_id=event_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
        )
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc

    return [DeliveryAttemptResponse.model_validate(a) for a in attempts]


@router.post("/{event_id}/retry", response_model=ManualRetryResponse)
def retry_notification(
    event_id: int,
    body: ManualRetryRequest | None = None,
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
):
    req = body or ManualRetryRequest()
    try:
        event, retried = manual_retry_notification(
            db,
            event_id=event_id,
            actor_user_id=principal.user_id,
            actor_role=principal.role,
            reason=req.reason,
            channels=[c.value for c in req.channels] if req.channels else None,
        )
    except ResourceNotFoundError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    except AccessDeniedError as exc:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail=str(exc)) from exc
    except InvalidOperationError as exc:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail=str(exc)) from exc

    return ManualRetryResponse(
        event_id=event.id,
        status=event.status,
        retried_channels=[d.channel for d in retried],
    )
