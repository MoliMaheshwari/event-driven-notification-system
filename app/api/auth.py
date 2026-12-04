from __future__ import annotations

from datetime import timedelta

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db, utc_now
from app.models.auth import ApiKey, RevokedToken
from app.schemas.auth import ApiKeyCreateRequest, ApiKeyCreateResponse, TokenResponse
from app.security import (
    Principal,
    create_access_token,
    create_api_key_record,
    get_current_principal,
    require_admin,
)

router = APIRouter(prefix="/api/v1/auth", tags=["auth"])


@router.post("/token", response_model=TokenResponse)
def issue_token(principal: Principal = Depends(get_current_principal)):
    """Exchange valid credentials (e.g. X-API-Key) for a short-lived JWT bearer token."""
    token = create_access_token(
        user_id=principal.user_id,
        role=principal.role,
        scopes=principal.scopes,
    )
    return TokenResponse(
        access_token=token,
        expires_in_seconds=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES * 60,
        user_id=principal.user_id,
        role=principal.role,
    )


@router.post("/revoke", status_code=status.HTTP_204_NO_CONTENT)
def revoke_current_token(
    db: Session = Depends(get_db),
    principal: Principal = Depends(get_current_principal),
):
    """Revoke the currently presented JWT bearer token by JTI."""
    if principal.auth_type != "jwt" or not principal.jti:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Only JWT bearer tokens can be revoked via this endpoint",
        )
    existing = db.query(RevokedToken).filter(RevokedToken.jti == principal.jti).first()
    if existing is None:
        db.add(
            RevokedToken(
                jti=principal.jti,
                expires_at=utc_now() + timedelta(minutes=settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES),
                revoked_at=utc_now(),
            )
        )
        db.commit()


@router.post("/api-keys", status_code=status.HTTP_201_CREATED, response_model=ApiKeyCreateResponse)
def create_api_key(
    body: ApiKeyCreateRequest,
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    expires_at = (
        utc_now() + timedelta(days=body.expires_in_days)
        if body.expires_in_days is not None
        else None
    )
    record, raw_key = create_api_key_record(
        db,
        owner_id=body.owner_id,
        name=body.name,
        role=body.role,
        expires_at=expires_at,
    )
    return ApiKeyCreateResponse(
        id=record.id,
        key_prefix=record.key_prefix,
        raw_key=raw_key,
        owner_id=record.owner_id,
        role=record.role,
        name=record.name,
        expires_at=record.expires_at,
    )


@router.delete("/api-keys/{key_id}", status_code=status.HTTP_204_NO_CONTENT)
def revoke_api_key(
    key_id: int,
    db: Session = Depends(get_db),
    _admin: Principal = Depends(require_admin),
):
    record = db.query(ApiKey).filter(ApiKey.id == key_id).first()
    if record is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")
    record.is_active = False
    record.revoked_at = utc_now()
    db.commit()
