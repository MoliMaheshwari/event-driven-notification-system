import random
from datetime import timedelta

from app.database import utc_now
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, EventStatus, FailureType
from app.providers.base import (
    PermanentProviderError,
    ProviderTimeoutError,
    TransientProviderError,
    UnsupportedChannelError,
)
from app.services.retry_service import (
    aggregate_event_status,
    classify_exception,
    compute_backoff_seconds,
    is_retry_budget_exhausted,
)


def test_exponential_backoff_with_jitter_bounds():
    rng = random.Random(42)
    d1 = compute_backoff_seconds(1, base_seconds=2.0, max_seconds=30.0, rng=rng)
    d2 = compute_backoff_seconds(2, base_seconds=2.0, max_seconds=30.0, rng=rng)
    d5 = compute_backoff_seconds(5, base_seconds=2.0, max_seconds=30.0, rng=rng)

    assert 1.0 <= d1 <= 2.0
    assert 2.0 <= d2 <= 4.0
    assert 15.0 <= d5 <= 30.0


def test_retry_budget_exhausted_by_count_and_age():
    now = utc_now()
    fresh = NotificationDelivery(
        event_id=1,
        channel="email",
        status=DeliveryStatus.RETRYING,
        created_at=now - timedelta(seconds=10),
    )
    assert is_retry_budget_exhausted(fresh, now=now, failed_attempts=2, max_retries=3, max_age_seconds=300) is False
    assert is_retry_budget_exhausted(fresh, now=now, failed_attempts=4, max_retries=3, max_age_seconds=300) is True

    expired = NotificationDelivery(
        event_id=1,
        channel="email",
        status=DeliveryStatus.RETRYING,
        created_at=now - timedelta(seconds=500),
    )
    assert is_retry_budget_exhausted(expired, now=now, failed_attempts=1, max_retries=5, max_age_seconds=300) is True


def test_exception_classification():
    assert classify_exception(ProviderTimeoutError("timed out", provider_name="email_smtp"))[:2] == (
        FailureType.PROVIDER_TIMEOUT,
        True,
    )
    assert classify_exception(TransientProviderError("421", provider_name="email_smtp"))[:2] == (
        FailureType.PROVIDER_ERROR,
        True,
    )
    assert classify_exception(PermanentProviderError("535", provider_name="email_smtp"))[:2] == (
        FailureType.PERMANENT_ERROR,
        False,
    )
    assert classify_exception(UnsupportedChannelError("no push"))[:2] == (
        FailureType.UNSUPPORTED_CHANNEL,
        False,
    )


def test_aggregate_event_status_transitions():
    def _d(status: DeliveryStatus) -> NotificationDelivery:
        return NotificationDelivery(event_id=1, channel="email", status=status)

    assert aggregate_event_status([_d(DeliveryStatus.DELIVERED), _d(DeliveryStatus.DELIVERED)]) == EventStatus.COMPLETED
    assert aggregate_event_status([_d(DeliveryStatus.DELIVERED), _d(DeliveryStatus.FAILED)]) == EventStatus.PARTIALLY_FAILED
    assert aggregate_event_status([_d(DeliveryStatus.DELIVERED), _d(DeliveryStatus.DEAD_LETTERED)]) == EventStatus.PARTIALLY_FAILED
    assert aggregate_event_status([_d(DeliveryStatus.FAILED), _d(DeliveryStatus.DEAD_LETTERED)]) == EventStatus.FAILED
    assert aggregate_event_status([_d(DeliveryStatus.DELIVERED), _d(DeliveryStatus.RETRYING)]) == EventStatus.PROCESSING
    assert aggregate_event_status([_d(DeliveryStatus.RATE_LIMITED)]) == EventStatus.PROCESSING
