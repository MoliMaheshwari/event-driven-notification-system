from __future__ import annotations

from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict


class InAppNotificationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: str
    event_id: int
    delivery_id: int
    title: str
    body: str
    data: dict[str, Any]
    is_read: bool
    read_at: datetime | None = None
    created_at: datetime


class InboxListResponse(BaseModel):
    items: list[InAppNotificationResponse]
    total: int
    unread_count: int
    limit: int
    offset: int
