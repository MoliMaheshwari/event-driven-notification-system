from __future__ import annotations

from datetime import datetime
from typing import TYPE_CHECKING

from sqlalchemy import (
    Boolean,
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
from app.models.enums import FailureType

if TYPE_CHECKING:
    from app.models.delivery import NotificationDelivery


class DeliveryAttempt(Base):
    """Append-only immutable audit record of each channel delivery attempt."""

    __tablename__ = "delivery_attempts"

    id: Mapped[int] = mapped_column(Integer, primary_key=True)
    event_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("notification_events.id", ondelete="RESTRICT"),
        nullable=False,
    )
    delivery_id: Mapped[int] = mapped_column(
        Integer,
        ForeignKey("notification_deliveries.id", ondelete="RESTRICT"),
        nullable=False,
    )
    channel: Mapped[str] = mapped_column(String(32), nullable=False)
    provider: Mapped[str | None] = mapped_column(String(64), nullable=True)
    attempt_number: Mapped[int] = mapped_column(Integer, nullable=False)
    status: Mapped[str] = mapped_column(String(32), nullable=False)
    success: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False)
    failure_type: Mapped[FailureType | None] = mapped_column(
        Enum(FailureType, name="failure_type"), nullable=True
    )
    failure_reason: Mapped[str | None] = mapped_column(String(1024), nullable=True)
    provider_message_id: Mapped[str | None] = mapped_column(String(255), nullable=True)
    latency_ms: Mapped[int | None] = mapped_column(Integer, nullable=True)
    created_at: Mapped[datetime] = mapped_column(
        DateTime(timezone=True), nullable=False, default=utc_now
    )

    delivery: Mapped[NotificationDelivery] = relationship(
        "NotificationDelivery", back_populates="attempts"
    )

    __table_args__ = (
        UniqueConstraint("delivery_id", "attempt_number", name="uq_delivery_attempt_number_by_delivery"),
        Index("ix_delivery_attempts_event_id", "event_id"),
        Index("ix_delivery_attempts_delivery_id", "delivery_id"),
        Index("ix_delivery_attempts_created_at", "created_at"),
    )
