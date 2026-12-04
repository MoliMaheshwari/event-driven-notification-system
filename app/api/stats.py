from __future__ import annotations

from fastapi import APIRouter, Depends
from sqlalchemy.orm import Session

from app.database import get_db
from app.security import Principal, require_admin
from app.services.stats_service import (
    get_delivery_stats,
    get_failure_breakdown,
    get_latency_stats,
)

router = APIRouter(prefix="/api/v1/stats", tags=["stats"])


@router.get("")
def delivery_stats(
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    return get_delivery_stats(db)


@router.get("/failures")
def failure_stats(
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    return get_failure_breakdown(db)


@router.get("/latency")
def latency_stats(
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    return get_latency_stats(db)
