from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    DateTime,
    Enum,
    ForeignKey,
    Index,
    Integer,
    String,
    UniqueConstraint,
)
from sqlalchemy.orm import Mapped, mapped_column, relationship

from app.database import Base, utc_now
from app.models.enums import OutboxStatus

if TYPE_CHECKING:
    from app.models.notification import NotificationEvent


class OutboxEvent(Base):
    """Durable transactional outbox record for tasks awaiting Celery dispatch."""

    __tablename__ = "outbox_events"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    notification_event_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("notification_events.id", ondelete="CASCADE"),
        nullable=False,
    )
    event_type: Mapped[str] = mapped_column(
        String(64), nullable=False, default="notification.accepted"
    )
    status: Mapped[OutboxStatus] = mapped_column(
        Enum(OutboxStatus, name="outbox_status"),
        nullable=False,
        default=OutboxStatus.PENDING,
    )
    publish_attempts: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_attempt_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    last_error: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    published_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)

    notification_event: Mapped[NotificationEvent] = relationship(
        "NotificationEvent", back_populates="outbox_events"
    )

    __table_args__ = (
        UniqueConstraint("notification_event_id", "event_type", name="uq_outbox_event_identity"),
        Index("ix_outbox_events_status_created", "status", "created_at"),
        Index("ix_outbox_events_notification_event_id", "notification_event_id"),
        Index("ix_outbox_events_lease", "status", "lease_expires_at"),
    )
