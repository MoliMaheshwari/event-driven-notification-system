import enum
from sqlalchemy import (
    Column, Integer, String, JSON,
    DateTime, Enum, Boolean, ForeignKey, UniqueConstraint
)
from sqlalchemy.sql import func
from db import Base


class EventStatus(str, enum.Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    DONE = "DONE"


class FailureType(str, enum.Enum):
    RATE_LIMITED = "RATE_LIMITED"
    PROVIDER_ERROR = "PROVIDER_ERROR"
    PROVIDER_TIMEOUT = "PROVIDER_TIMEOUT"
    UNKNOWN = "UNKNOWN"


class NotificationEvent(Base):
    __tablename__ = "notification_events"

    id = Column(Integer, primary_key=True)
    user_id = Column(String, nullable=False)
    event_type = Column(String, nullable=False)
    payload = Column(JSON, nullable=False)
    channels = Column(JSON, nullable=False)
    status = Column(Enum(EventStatus), default=EventStatus.PENDING)
    idempotency_key = Column(String, nullable=False)
    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint("idempotency_key", name="uq_idempotency_key"),
    )


class DeliveryAttempt(Base):
    __tablename__ = "delivery_attempts"

    id = Column(Integer, primary_key=True)
    event_id = Column(Integer, ForeignKey("notification_events.id"), nullable=False)
    channel = Column(String, nullable=False)
    attempt_number = Column(Integer, nullable=False)

    success = Column(Boolean, default=False)
    failure_type = Column(Enum(FailureType), nullable=True)
    failure_reason = Column(String, nullable=True)
    latency_ms = Column(Integer)

    created_at = Column(DateTime(timezone=True), server_default=func.now())

    __table_args__ = (
        UniqueConstraint(
            "event_id",
            "channel",
            "attempt_number",
            name="uq_delivery_attempt_dedup",
        ),
    )
