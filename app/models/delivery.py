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
from app.models.enums import DeliveryStatus, FailureType

if TYPE_CHECKING:
    from app.models.attempt import DeliveryAttempt
    from app.models.notification import NotificationEvent


class NotificationDelivery(Base):
    """Current delivery state for a single channel of a notification event."""

    __tablename__ = "notification_deliveries"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("notification_events.id", ondelete="CASCADE"),
        nullable=False,
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    recipient: Mapped[str | None] = mapped_column(String(320), nullable=True)
    status: Mapped[DeliveryStatus] = mapped_column(
        Enum(DeliveryStatus, name="delivery_status"),
        nullable=False,
        default=DeliveryStatus.PENDING,
    )
    attempt_count: Mapped[int] = mapped_column(Integer, nullable=False, default=0)
    next_retry_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    lease_owner: Mapped[str | None] = mapped_column(String(128), nullable=True)
    lease_expires_at: Mapped[datetime | None] = mapped_column(
        DateTime(timezone=True), nullable=True
    )
    provider_name: Mapped[str | None] = mapped_column(String(64), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    last_error_type: Mapped[FailureType | None] = mapped_column(
        Enum(FailureType, name="failure_type"), nullable=True
    )
    last_error_reason: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    delivered_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )
    updated_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now, onupdate=utc_now
    )

    event: Mapped[NotificationEvent] = relationship(
        "NotificationEvent", back_populates="deliveries"
    )
    attempts: Mapped[list[DeliveryAttempt]] = relationship(
        "DeliveryAttempt", back_populates="delivery"
    )

    __table_args__ = (
        UniqueConstraint("event_id", "channel", name="uq_notification_delivery_event_channel"),
        Index("ix_notification_deliveries_status_retry", "status", "next_retry_at"),
        Index("ix_notification_deliveries_lease", "status", "lease_expires_at"),
        Index("ix_notification_deliveries_event_id", "event_id"),
        Index("ix_notification_deliveries_created_at", "created_at"),
    )
