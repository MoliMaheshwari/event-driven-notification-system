from sqlalchemy import func
from db import SessionLocal
from models import DeliveryAttempt, FailureType


def get_delivery_stats():
    db = SessionLocal()
    try:
        total = db.query(func.count(DeliveryAttempt.id)).scalar()

        success = (
            db.query(func.count(DeliveryAttempt.id))
            .filter(DeliveryAttempt.success.is_(True))
            .scalar()
        )

        failed = total - success

        retries = (
            db.query(func.count(DeliveryAttempt.id))
            .filter(DeliveryAttempt.attempt_number > 1)
            .scalar()
        )

        return {
            "total_attempts": total,
            "successful": success,
            "failed": failed,
            "retries": retries,
        }
    finally:
        db.close()


def get_failure_breakdown():
    db = SessionLocal()
    try:
        rows = (
            db.query(
                DeliveryAttempt.failure_type,
                func.count(DeliveryAttempt.id),
            )
            .filter(DeliveryAttempt.failure_type.isnot(None))
            .group_by(DeliveryAttempt.failure_type)
            .all()
        )

        result = {}

        for failure_type, count in rows:
            if failure_type is None:
                continue
            result[failure_type.value] = count

        return result

    finally:
        db.close()


def get_latency_stats():
    db = SessionLocal()
    try:
        row = (
            db.query(
                func.avg(DeliveryAttempt.latency_ms),
                func.max(DeliveryAttempt.latency_ms),
            )
            .filter(DeliveryAttempt.latency_ms.isnot(None))
            .one()
        )

        return {
            "avg_latency_ms": int(row[0]) if row[0] else None,
            "max_latency_ms": row[1],
        }
    finally:
        db.close()
