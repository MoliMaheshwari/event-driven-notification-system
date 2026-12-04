from __future__ import annotations

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy import text
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db
from app.monitoring.metrics import render_prometheus_metrics
from app.services.rate_limit_service import get_redis_client

router = APIRouter(tags=["health"])


def check_redis_health() -> tuple[bool, str]:
    try:
        client = get_redis_client()
        ok = bool(client.ping())
        return ok, "ok" if ok else "ping returned false"
    except Exception as exc:
        return False, str(exc)


@router.get("/health/live")
def liveness():
    return {"status": "alive"}


@router.get("/health/ready")
def readiness(response: Response, db: Session = Depends(get_db)):
    db_ok = False
    db_detail = "ok"
    try:
        db.execute(text("SELECT 1"))
        db_ok = True
    except Exception as exc:
        db_detail = str(exc)

    redis_ok, redis_detail = check_redis_health()

    ready = db_ok and redis_ok
    if not ready:
        response.status_code = status.HTTP_503_SERVICE_UNAVAILABLE

    return {
        "status": "ready" if ready else "degraded",
        "dependencies": {
            "database": {"healthy": db_ok, "detail": db_detail},
            "redis": {"healthy": redis_ok, "detail": redis_detail},
        },
        "channels": {
            "email": settings.EMAIL_PROVIDER,
            "inapp": "database",
            "push": "mock" if settings.PUSH_PROVIDER_ENABLED else "unsupported",
        },
    }


@router.get("/metrics")
def metrics():
    data, content_type = render_prometheus_metrics()
    return Response(content=data, media_type=content_type)
