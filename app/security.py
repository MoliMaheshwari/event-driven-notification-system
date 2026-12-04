from __future__ import annotations

import hashlib
import hmac
import secrets
import uuid
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone

import jwt
from fastapi import Depends, Header, HTTPException, status
from sqlalchemy.orm import Session

from app.config import settings
from app.database import get_db, utc_now
from app.models.auth import ApiKey, RevokedToken


@dataclass(frozen=True)
class Principal:
    """Authenticated caller identity derived from verified credentials."""

    user_id: str
    role: str
    auth_type: str
    jti: str | None = None
    scopes: tuple[str, ...] = ()


def hash_api_key(raw_key: str) -> str:
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def create_access_token(
    *,
    user_id: str,
    role: str = "user",
    expires_minutes: int | None = None,
    scopes: list[str] | tuple[str, ...] = (),
) -> str:
    now = utc_now()
    ttl = expires_minutes if expires_minutes is not None else settings.JWT_ACCESS_TOKEN_EXPIRE_MINUTES
    payload = {
        "sub": user_id,
        "role": role,
        "scopes": list(scopes),
        "iss": settings.JWT_ISSUER,
        "iat": int(now.timestamp()),
        "exp": int((now + timedelta(minutes=ttl)).timestamp()),
        "jti": uuid.uuid4().hex,
    }
    return jwt.encode(payload, settings.JWT_SECRET_KEY, algorithm=settings.JWT_ALGORITHM)


def create_api_key_record(
    db: Session,
    *,
    owner_id: str,
    name: str,
    role: str = "user",
    expires_at: datetime | None = None,
) -> tuple[ApiKey, str]:
    raw_key = f"nsk_{secrets.token_urlsafe(32)}"
    record = ApiKey(
        key_prefix=raw_key[:12],
        key_hash=hash_api_key(raw_key),
        owner_id=owner_id,
        role=role,
        name=name,
        is_active=True,
        expires_at=expires_at,
        created_at=utc_now(),
    )
    db.add(record)
    db.commit()
    db.refresh(record)
    return record, raw_key


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def _authenticate_jwt(token: str, db: Session) -> Principal:
    try:
        payload = jwt.decode(
            token,
            settings.JWT_SECRET_KEY,
            algorithms=[settings.JWT_ALGORITHM],
            issuer=settings.JWT_ISSUER,
            options={"require": ["sub", "exp", "jti"]},
        )
    except jwt.PyJWTError as exc:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail=f"Invalid or expired bearer token: {exc}",
            headers={"WWW-Authenticate": "Bearer"},
        ) from exc

    jti = str(payload["jti"])
    revoked = db.query(RevokedToken).filter(RevokedToken.jti == jti).first()
    if revoked is not None:
        raise HTTPException(
            status_code=status.HTTP_401_UNAUTHORIZED,
            detail="Bearer token has been revoked",
            headers={"WWW-Authenticate": "Bearer"},
        )

    scopes = tuple(str(s) for s in (payload.get("scopes") or []))
    return Principal(
        user_id=str(payload["sub"]),
        role=str(payload.get("role") or "user"),
        auth_type="jwt",
        jti=jti,
        scopes=scopes,
    )


def _authenticate_api_key(raw_key: str, db: Session) -> Principal:
    key_digest = hash_api_key(raw_key)
    now = utc_now()

    record = db.query(ApiKey).filter(ApiKey.key_hash == key_digest).first()
    if record is not None:
        if not record.is_active or record.revoked_at is not None:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API key has been revoked or deactivated",
            )
        if record.expires_at is not None and _as_utc(record.expires_at) <= now:
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="API key has expired",
            )
        return Principal(
            user_id=record.owner_id,
            role=record.role,
            auth_type="api_key",
        )

    for entry in settings.parse_bootstrap_api_keys():
        expected_hash = entry.get("key_hash") or (
            hash_api_key(entry["key"]) if entry.get("key") else ""
        )
        if expected_hash and hmac.compare_digest(key_digest, expected_hash):
            return Principal(
                user_id=str(entry["owner_id"]),
                role=str(entry.get("role", "user")),
                auth_type="api_key",
            )

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Invalid API key",
    )


def get_current_principal(
    db: Session = Depends(get_db),
    authorization: str | None = Header(default=None),
    x_api_key: str | None = Header(default=None, alias="X-API-Key"),
) -> Principal:
    """Resolve authenticated caller from Bearer JWT or X-API-Key header."""
    if not settings.AUTH_ENABLED:
        return Principal(user_id="dev-user", role="admin", auth_type="dev_bypass")

    if authorization:
        parts = authorization.split(" ", 1)
        if len(parts) != 2 or parts[0].lower() != "bearer" or not parts[1].strip():
            raise HTTPException(
                status_code=status.HTTP_401_UNAUTHORIZED,
                detail="Invalid Authorization header format",
                headers={"WWW-Authenticate": "Bearer"},
            )
        return _authenticate_jwt(parts[1].strip(), db)

    if x_api_key:
        return _authenticate_api_key(x_api_key.strip(), db)

    raise HTTPException(
        status_code=status.HTTP_401_UNAUTHORIZED,
        detail="Authentication credentials required (Bearer token or X-API-Key)",
        headers={"WWW-Authenticate": "Bearer"},
    )


def require_admin(principal: Principal = Depends(get_current_principal)) -> Principal:
    if principal.role != "admin":
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Administrator role required",
        )
    return principal
