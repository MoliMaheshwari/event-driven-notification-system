from __future__ import annotations

import random
from datetime import datetime, timedelta, timezone

from app.config import settings
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, EventStatus, FailureType
from app.providers.base import ProviderError


def compute_backoff_seconds(
    attempt_number: int,
    *,
    base_seconds: float | None = None,
    max_seconds: float | None = None,
    rng: random.Random | None = None,
) -> float:
    """Compute exponential backoff with equal jitter."""
    base = base_seconds if base_seconds is not None else settings.DELIVERY_BASE_BACKOFF_SECONDS
    cap = max_seconds if max_seconds is not None else settings.DELIVERY_MAX_BACKOFF_SECONDS
    exp = min(cap, base * (2 ** max(attempt_number - 1, 0)))
    random_gen = rng or random
    # Equal jitter: [exp/2, exp] keeps backoff bounded and avoids thundering herds.
    return round((exp / 2.0) + random_gen.uniform(0.0, exp / 2.0), 3)


def _as_utc(dt: datetime) -> datetime:
    if dt.tzinfo is None:
        return dt.replace(tzinfo=timezone.utc)
    return dt.astimezone(timezone.utc)


def is_retry_budget_exhausted(
    delivery: NotificationDelivery,
    *,
    now: datetime,
    failed_attempts: int,
    max_retries: int | None = None,
    max_age_seconds: int | None = None,
) -> bool:
    """Return True if retry count or maximum retry age has been exhausted."""
    retry_limit = max_retries if max_retries is not None else settings.DELIVERY_MAX_RETRIES
    age_limit = max_age_seconds if max_age_seconds is not None else settings.DELIVERY_MAX_RETRY_AGE_SECONDS

    if failed_attempts > retry_limit:
        return True

    age = (_as_utc(now) - _as_utc(delivery.created_at)).total_seconds()
    return age >= age_limit


def next_retry_timestamp(
    attempt_number: int,
    *,
    now: datetime,
    rng: random.Random | None = None,
) -> datetime:
    delay = compute_backoff_seconds(attempt_number, rng=rng)
    return _as_utc(now) + timedelta(seconds=delay)


def classify_exception(exc: Exception) -> tuple[FailureType, bool, str, str]:
    """Classify provider/delivery exception into (failure_type, retryable, provider, reason)."""
    if isinstance(exc, ProviderError):
        return (
            exc.failure_type,
            exc.retryable,
            exc.provider_name,
            str(exc)[:1000],
        )
    if isinstance(exc, TimeoutError):
        return (FailureType.PROVIDER_TIMEOUT, True, "unknown", str(exc)[:1000])
    return (FailureType.PROVIDER_ERROR, True, "unknown", str(exc)[:1000])


def aggregate_event_status(deliveries: list[NotificationDelivery]) -> EventStatus:
    """Compute the parent NotificationEvent status from all channel deliveries."""
    if not deliveries:
        return EventStatus.FAILED

    statuses = {d.status for d in deliveries}
    non_terminal = {
        DeliveryStatus.PENDING,
        DeliveryStatus.PROCESSING,
        DeliveryStatus.RETRYING,
        DeliveryStatus.RATE_LIMITED,
    }
    if statuses & non_terminal:
        return EventStatus.PROCESSING

    if statuses == {DeliveryStatus.DELIVERED}:
        return EventStatus.COMPLETED

    if DeliveryStatus.DELIVERED in statuses:
        return EventStatus.PARTIALLY_FAILED

    return EventStatus.FAILED
