from __future__ import annotations

from dataclasses import dataclass
from typing import Any

import redis

from app.config import settings
from app.monitoring.logging import get_logger
from app.monitoring.metrics import RATE_LIMIT_REJECTIONS

logger = get_logger(__name__)

# Atomic fixed-window counter: increments key and sets TTL only when newly created.
_ATOMIC_RATE_LIMIT_LUA = """
local current = redis.call("INCR", KEYS[1])
if tonumber(current) == 1 then
    redis.call("EXPIRE", KEYS[1], ARGV[1])
end
local ttl = redis.call("TTL", KEYS[1])
return {current, ttl}
"""


@dataclass(frozen=True)
class RateLimitDecision:
    allowed: bool
    current: int
    limit: int
    retry_after_seconds: int


def get_redis_client() -> redis.Redis:
    return redis.Redis.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_timeout=settings.REDIS_SOCKET_TIMEOUT,
        socket_connect_timeout=settings.REDIS_SOCKET_CONNECT_TIMEOUT,
    )


class RateLimiter:
    """Atomic Redis rate limiter with separate ingestion and delivery quotas."""

    def __init__(self, redis_client: Any | None = None) -> None:
        self._client = redis_client

    @property
    def client(self) -> Any:
        if self._client is None:
            self._client = get_redis_client()
        return self._client

    def _channel_limit(self, channel: str) -> int | None:
        mapping = {
            "email": settings.RATE_LIMIT_EMAIL_PER_USER,
            "push": settings.RATE_LIMIT_PUSH_PER_USER,
            "inapp": settings.RATE_LIMIT_INAPP_PER_USER,
        }
        return mapping.get(channel)

    def _consume(self, key: str, limit: int, window_seconds: int, scope: str, channel: str) -> RateLimitDecision:
        try:
            try:
                script = self.client.register_script(_ATOMIC_RATE_LIMIT_LUA)
                current_raw, ttl_raw = script(keys=[key], args=[window_seconds])
            except redis.exceptions.ResponseError as lua_exc:
                if "unknown command" not in str(lua_exc).lower():
                    raise
                pipe = self.client.pipeline(transaction=True)
                pipe.set(key, 0, ex=window_seconds, nx=True)
                pipe.incr(key)
                pipe.ttl(key)
                _, current_raw, ttl_raw = pipe.execute()
            current = int(current_raw)
            ttl = max(int(ttl_raw), 1)
        except Exception as exc:
            # Fail open on transient Redis unavailability so durable Postgres ingestion/delivery continues.
            logger.warning(
                "Rate limiter Redis unavailable; failing open",
                extra={"channel": channel, "error_category": "REDIS_UNAVAILABLE", "context": {"err": str(exc)}},
            )
            return RateLimitDecision(allowed=True, current=0, limit=limit, retry_after_seconds=0)

        allowed = current <= limit
        if not allowed:
            RATE_LIMIT_REJECTIONS.labels(scope=scope, channel=channel).inc()
        return RateLimitDecision(
            allowed=allowed,
            current=current,
            limit=limit,
            retry_after_seconds=0 if allowed else ttl,
        )

    def check_ingest_limit(self, user_id: str) -> RateLimitDecision:
        """Rate-limit API acceptance requests per user/tenant."""
        key = f"ratelimit:ingest:{user_id}"
        return self._consume(
            key=key,
            limit=settings.RATE_LIMIT_INGEST_PER_USER,
            window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
            scope="ingest",
            channel="api",
        )

    def check_delivery_limit(self, user_id: str, channel: str) -> RateLimitDecision:
        """Rate-limit outbound provider deliveries per user and channel."""
        limit = self._channel_limit(channel)
        if not limit:
            return RateLimitDecision(allowed=True, current=0, limit=0, retry_after_seconds=0)

        key = f"ratelimit:delivery:{user_id}:{channel}"
        return self._consume(
            key=key,
            limit=limit,
            window_seconds=settings.RATE_LIMIT_WINDOW_SECONDS,
            scope="delivery",
            channel=channel,
        )
