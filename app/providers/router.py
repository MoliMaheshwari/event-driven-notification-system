from __future__ import annotations

import threading
import time
from typing import Any

from app.config import settings
from app.models.enums import Channel
from app.monitoring.metrics import CIRCUIT_BREAKER_STATE
from app.providers.base import NotificationProvider, UnsupportedChannelError
from app.providers.email import MockEmailProvider, SMTPEmailProvider
from app.providers.inapp import InAppProvider
from app.providers.push import PushProvider


def get_provider(channel: str) -> NotificationProvider:
    """Resolve the configured provider implementation for a channel."""
    normalized = (channel or "").strip().lower()
    if normalized == Channel.EMAIL.value:
        if settings.EMAIL_PROVIDER == "smtp":
            return SMTPEmailProvider()
        return MockEmailProvider()

    if normalized == Channel.PUSH.value:
        return PushProvider()

    if normalized == Channel.INAPP.value:
        return InAppProvider()

    raise UnsupportedChannelError(f"Unsupported channel: {channel}", provider_name="unknown")


class ProviderCircuitBreaker:
    """Simple threshold circuit breaker backed by Redis with in-memory fallback."""

    def __init__(self, redis_client: Any = None) -> None:
        self._redis = redis_client
        self._lock = threading.Lock()
        self._failures: dict[str, int] = {}
        self._opened_until: dict[str, float] = {}

    def is_open(self, provider_name: str) -> bool:
        if self._redis is not None:
            try:
                val = self._redis.get(f"cb:open:{provider_name}")
                is_open = val is not None
                CIRCUIT_BREAKER_STATE.labels(provider=provider_name).set(1 if is_open else 0)
                return is_open
            except Exception:
                pass

        with self._lock:
            until = self._opened_until.get(provider_name, 0.0)
            is_open = time.monotonic() < until
            if not is_open and provider_name in self._opened_until:
                del self._opened_until[provider_name]
                self._failures[provider_name] = 0
            CIRCUIT_BREAKER_STATE.labels(provider=provider_name).set(1 if is_open else 0)
            return is_open

    def record_success(self, provider_name: str) -> None:
        if self._redis is not None:
            try:
                self._redis.delete(f"cb:failures:{provider_name}", f"cb:open:{provider_name}")
                CIRCUIT_BREAKER_STATE.labels(provider=provider_name).set(0)
                return
            except Exception:
                pass

        with self._lock:
            self._failures[provider_name] = 0
            self._opened_until.pop(provider_name, None)
            CIRCUIT_BREAKER_STATE.labels(provider=provider_name).set(0)

    def record_transient_failure(self, provider_name: str) -> bool:
        """Increment failure counter and open circuit if threshold is reached."""
        threshold = settings.CIRCUIT_BREAKER_FAILURE_THRESHOLD
        recovery_s = settings.CIRCUIT_BREAKER_RECOVERY_SECONDS

        if self._redis is not None:
            try:
                fail_key = f"cb:failures:{provider_name}"
                count = int(self._redis.incr(fail_key))
                if count == 1:
                    self._redis.expire(fail_key, recovery_s)
                if count >= threshold:
                    self._redis.setex(f"cb:open:{provider_name}", recovery_s, "1")
                    CIRCUIT_BREAKER_STATE.labels(provider=provider_name).set(1)
                    return True
                return False
            except Exception:
                pass

        with self._lock:
            count = self._failures.get(provider_name, 0) + 1
            self._failures[provider_name] = count
            if count >= threshold:
                self._opened_until[provider_name] = time.monotonic() + recovery_s
                CIRCUIT_BREAKER_STATE.labels(provider=provider_name).set(1)
                return True
            return False
