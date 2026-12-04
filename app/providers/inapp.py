from __future__ import annotations

import time
from typing import Any

from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.database import session_scope, utc_now
from app.models.inbox import InAppNotification
from app.providers.base import (
    NotificationProvider,
    PermanentProviderError,
    ProviderRequest,
    ProviderResult,
)


class InAppProvider(NotificationProvider):
    """Persistent database-backed in-app inbox provider."""

    provider_name = "inapp_db"

    def send(self, request: ProviderRequest, db: Any = None) -> ProviderResult:
        start = time.monotonic()
        target_user_id = (request.recipient or request.user_id or "").strip()
        if not target_user_id:
            raise PermanentProviderError(
                "In-app recipient user_id is required",
                provider_name=self.provider_name,
            )

        title = str(
            request.payload.get("title")
            or request.payload.get("subject")
            or request.event_type
        )[:255]
        body = str(
            request.payload.get("message")
            or request.payload.get("body")
            or ""
        )

        if isinstance(db, Session):
            inbox_id = self._upsert_inbox_entry(db, request, target_user_id, title, body)
        else:
            with session_scope() as scoped_db:
                inbox_id = self._upsert_inbox_entry(scoped_db, request, target_user_id, title, body)

        latency_ms = int((time.monotonic() - start) * 1000)
        return ProviderResult(
            provider_name=self.provider_name,
            provider_message_id=f"inapp-{inbox_id}",
            latency_ms=latency_ms,
            metadata={"inapp_notification_id": inbox_id, "user_id": target_user_id},
        )

    @staticmethod
    def _upsert_inbox_entry(
        db: Session,
        request: ProviderRequest,
        target_user_id: str,
        title: str,
        body: str,
    ) -> int:
        existing = (
            db.query(InAppNotification)
            .filter(InAppNotification.delivery_id == request.delivery_id)
            .first()
        )
        if existing:
            return existing.id

        entry = InAppNotification(
            user_id=target_user_id,
            event_id=request.event_id,
            delivery_id=request.delivery_id,
            title=title,
            body=body,
            data=request.payload,
            is_read=False,
            created_at=utc_now(),
        )
        try:
            with db.begin_nested():
                db.add(entry)
                db.flush()
            return entry.id
        except IntegrityError:
            existing = (
                db.query(InAppNotification)
                .filter(InAppNotification.delivery_id == request.delivery_id)
                .one()
            )
            return existing.id
