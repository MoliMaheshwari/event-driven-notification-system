import enum
from fastapi import FastAPI
from sqlalchemy import (
    create_engine, Column, Integer, String, JSON,
    DateTime, Enum, UniqueConstraint
)
from sqlalchemy.orm import declarative_base, sessionmaker
from sqlalchemy.sql import func

from config import settings

from pydantic import BaseModel
from typing import List, Dict

from sqlalchemy import Boolean, ForeignKey

from tasks.delivery import deliver_notification

from db import engine, SessionLocal, Base
from models import NotificationEvent
from tasks.delivery import deliver_notification


from stats_service import (
    get_delivery_stats,
    get_failure_breakdown,
    get_latency_stats,
)



class NotifyRequest(BaseModel):
    user_id: str
    event_type: str
    payload: Dict
    channels: List[str]
    idempotency_key: str


from sqlalchemy.orm import Session

def get_db():
    db = SessionLocal()
    try:
        yield db
    finally:
        db.close()



engine = create_engine(settings.DATABASE_URL)
SessionLocal = sessionmaker(bind=engine)
Base = declarative_base()



class EventStatus(str, enum.Enum):
    PENDING = "PENDING"
    PROCESSING = "PROCESSING"
    DONE = "DONE"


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
    failure_reason = Column(String, nullable=True)
    latency_ms = Column(Integer, nullable=True)

    created_at = Column(DateTime(timezone=True), server_default=func.now())




app = FastAPI(title="Notification System")


@app.on_event("startup")
def startup():
    Base.metadata.create_all(bind=engine)


@app.get("/health")
def health():
    return {"status": "ok"}

@app.get("/stats")
def stats():
    return get_delivery_stats()


@app.get("/stats/failures")
def failure_stats():
    return get_failure_breakdown()


@app.get("/stats/latency")
def latency_stats():
    return get_latency_stats()



from fastapi import Depends, status
from sqlalchemy.exc import IntegrityError


@app.post("/notify", status_code=status.HTTP_202_ACCEPTED)
def notify(data: NotifyRequest, db: Session = Depends(get_db)):
    event = NotificationEvent(
        user_id=data.user_id,
        event_type=data.event_type,
        payload=data.payload,
        channels=data.channels,
        idempotency_key=data.idempotency_key,
    )

    db.add(event)

    try:
        db.commit()
    except IntegrityError:
        db.rollback()
       
        event = (
            db.query(NotificationEvent)
            .filter_by(idempotency_key=data.idempotency_key)
            .one()
        )
    deliver_notification.delay(event.id)

    return {
        "event_id": event.id,
        "status": "accepted",
    }
