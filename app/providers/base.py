from __future__ import annotations

from abc import ABC, abstractmethod
from dataclasses import dataclass, field
from typing import Any

from app.models.enums import FailureType


@dataclass(frozen=True)
class ProviderRequest:
    """Explicit provider delivery request."""

    event_id: int
    delivery_id: int
    user_id: str
    channel: str
    recipient: str
    event_type: str
    payload: dict[str, Any]
    idempotency_key: str
    correlation_id: str | None = None


@dataclass(frozen=True)
class ProviderResult:
    """Structured response returned by a notification provider."""

    provider_name: str
    provider_message_id: str
    latency_ms: int = 0
    metadata: dict[str, Any] = field(default_factory=dict)


class ProviderError(Exception):
    """Base error raised by providers with retryability classification."""

    def __init__(
        self,
        message: str,
        *,
        failure_type: FailureType = FailureType.PROVIDER_ERROR,
        retryable: bool = True,
        provider_name: str = "unknown",
        status_code: int | None = None,
    ) -> None:
        super().__init__(message)
        self.failure_type = failure_type
        self.retryable = retryable
        self.provider_name = provider_name
        self.status_code = status_code


class ProviderTimeoutError(ProviderError):
    def __init__(self, message: str, *, provider_name: str = "unknown") -> None:
        super().__init__(
            message,
            failure_type=FailureType.PROVIDER_TIMEOUT,
            retryable=True,
            provider_name=provider_name,
        )


class TransientProviderError(ProviderError):
    def __init__(
        self,
        message: str,
        *,
        provider_name: str = "unknown",
        status_code: int | None = None,
    ) -> None:
        super().__init__(
            message,
            failure_type=FailureType.PROVIDER_ERROR,
            retryable=True,
            provider_name=provider_name,
            status_code=status_code,
        )


class PermanentProviderError(ProviderError):
    def __init__(
        self,
        message: str,
        *,
        provider_name: str = "unknown",
        status_code: int | None = None,
    ) -> None:
        super().__init__(
            message,
            failure_type=FailureType.PERMANENT_ERROR,
            retryable=False,
            provider_name=provider_name,
            status_code=status_code,
        )


class UnsupportedChannelError(ProviderError):
    def __init__(self, message: str, *, provider_name: str = "unsupported") -> None:
        super().__init__(
            message,
            failure_type=FailureType.UNSUPPORTED_CHANNEL,
            retryable=False,
            provider_name=provider_name,
        )


class CircuitOpenError(ProviderError):
    def __init__(self, message: str, *, provider_name: str = "unknown") -> None:
        super().__init__(
            message,
            failure_type=FailureType.CIRCUIT_OPEN,
            retryable=True,
            provider_name=provider_name,
        )


class NotificationProvider(ABC):
    """Base interface for all notification channel providers."""

    provider_name: str = "base"

    @abstractmethod
    def send(self, request: ProviderRequest, db: Any = None) -> ProviderResult:
        """Send a notification and return a structured result or raise ProviderError."""
        raise NotImplementedError
