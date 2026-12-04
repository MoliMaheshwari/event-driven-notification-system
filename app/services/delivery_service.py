from __future__ import annotations

import time
import uuid
from datetime import timedelta

from sqlalchemy import and_, func, or_
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session

from app.config import settings
from app.database import session_scope, utc_now
from app.models.attempt import DeliveryAttempt
from app.models.delivery import NotificationDelivery
from app.models.enums import DeliveryStatus, EventStatus, FailureType
from app.models.notification import NotificationEvent
from app.monitoring.logging import correlation_id_ctx, get_logger
from app.monitoring.metrics import (
    DELIVERY_ATTEMPTS,
    DELIVERY_LATENCY_SECONDS,
    DELIVERY_RETRIES,
    NOTIFICATIONS_TERMINAL,
)
from app.providers.base import CircuitOpenError, ProviderRequest
from app.providers.router import ProviderCircuitBreaker, get_provider
from app.services.rate_limit_service import RateLimiter
from app.services.retry_service import (
    aggregate_event_status,
    classify_exception,
    is_retry_budget_exhausted,
    next_retry_timestamp,
)

logger = get_logger(__name__)

TERMINAL_DELIVERY_STATUSES = frozenset(
    {
        DeliveryStatus.DELIVERED,
        DeliveryStatus.FAILED,
        DeliveryStatus.DEAD_LETTERED,
    }
)


def _eligible_delivery_filter(now):
    return or_(
        and_(
            NotificationDelivery.status.in_(
                [
                    DeliveryStatus.PENDING,
                    DeliveryStatus.RETRYING,
                    DeliveryStatus.RATE_LIMITED,
                ]
            ),
            or_(
                NotificationDelivery.next_retry_at.is_(None),
                NotificationDelivery.next_retry_at <= now,
            ),
        ),
        and_(
            NotificationDelivery.status == DeliveryStatus.PROCESSING,
            NotificationDelivery.lease_expires_at.isnot(None),
            NotificationDelivery.lease_expires_at < now,
        ),
    )


def claim_due_deliveries(
    db: Session,
    *,
    worker_id: str,
    event_id: int | None = None,
    limit: int = 20,
    lease_seconds: int | None = None,
) -> list[int]:
    """Atomically claim due or lease-expired deliveries and commit the lease."""
    now = utc_now()
    lease_ttl = lease_seconds if lease_seconds is not None else settings.DELIVERY_LEASE_SECONDS
    lease_until = now + timedelta(seconds=lease_ttl)

    query = db.query(NotificationDelivery).filter(_eligible_delivery_filter(now))
    if event_id is not None:
        query = query.filter(NotificationDelivery.event_id == event_id)
    query = query.order_by(NotificationDelivery.id.asc()).limit(limit)

    dialect = db.bind.dialect.name if db.bind is not None else "sqlite"
    claimed_ids: list[int] = []

    if dialect == "postgresql":
        rows = query.with_for_update(skip_locked=True).all()
        for row in rows:
            row.status = DeliveryStatus.PROCESSING
            row.lease_owner = worker_id
            row.lease_expires_at = lease_until
            row.updated_at = now
            claimed_ids.append(row.id)
        if claimed_ids:
            _mark_events_processing(db, {row.event_id for row in rows}, now)
        db.commit()
        return claimed_ids

    # Dialect-safe fallback (e.g. SQLite): conditional atomic UPDATE per candidate row.
    candidates = query.all()
    affected_events: set[int] = set()
    for candidate in candidates:
        updated = (
            db.query(NotificationDelivery)
            .filter(
                NotificationDelivery.id == candidate.id,
                _eligible_delivery_filter(now),
            )
            .update(
                {
                    NotificationDelivery.status: DeliveryStatus.PROCESSING,
                    NotificationDelivery.lease_owner: worker_id,
                    NotificationDelivery.lease_expires_at: lease_until,
                    NotificationDelivery.updated_at: now,
                },
                synchronize_session=False,
            )
        )
        if updated == 1:
            claimed_ids.append(candidate.id)
            affected_events.add(candidate.event_id)

    if affected_events:
        _mark_events_processing(db, affected_events, now)
    db.commit()
    return claimed_ids


def _mark_events_processing(db: Session, event_ids: set[int], now) -> None:
    if not event_ids:
        return
    (
        db.query(NotificationEvent)
        .filter(
            NotificationEvent.id.in_(event_ids),
            NotificationEvent.status == EventStatus.PENDING,
        )
        .update(
            {
                NotificationEvent.status: EventStatus.PROCESSING,
                NotificationEvent.updated_at: now,
            },
            synchronize_session=False,
        )
    )


def _refresh_event_status(db: Session, event_id: int, now) -> EventStatus:
    event = db.query(NotificationEvent).filter(NotificationEvent.id == event_id).one()
    deliveries = (
        db.query(NotificationDelivery)
        .filter(NotificationDelivery.event_id == event_id)
        .all()
    )
    prev_status = event.status
    new_status = aggregate_event_status(deliveries)
    event.status = new_status
    event.updated_at = now
    if prev_status != new_status and new_status in {
        EventStatus.COMPLETED,
        EventStatus.PARTIALLY_FAILED,
        EventStatus.FAILED,
    }:
        NOTIFICATIONS_TERMINAL.labels(status=new_status.value).inc()
    return new_status


def _count_retryable_failures(db: Session, delivery_id: int) -> int:
    return (
        db.query(func.count(DeliveryAttempt.id))
        .filter(
            DeliveryAttempt.delivery_id == delivery_id,
            DeliveryAttempt.success.is_(False),
            DeliveryAttempt.failure_type != FailureType.RATE_LIMITED,
        )
        .scalar()
        or 0
    )


def _record_attempt_safely(db: Session, attempt: DeliveryAttempt) -> None:
    try:
        with db.begin_nested():
            db.add(attempt)
            db.flush()
    except IntegrityError:
        # Duplicate attempt number indicates concurrent/replayed completion; ignore cleanly.
        logger.warning(
            "Duplicate delivery attempt suppressed by unique constraint",
            extra={
                "notification_id": attempt.event_id,
                "delivery_id": attempt.delivery_id,
                "attempt_number": attempt.attempt_number,
                "channel": attempt.channel,
            },
        )


def process_claimed_delivery(
    delivery_id: int,
    *,
    worker_id: str,
    rate_limiter: RateLimiter | None = None,
    circuit_breaker: ProviderCircuitBreaker | None = None,
) -> DeliveryStatus | None:
    """Execute one claimed delivery outside long DB transactions and persist outcome."""
    limiter = rate_limiter or RateLimiter()
    breaker = circuit_breaker or ProviderCircuitBreaker()

    # Step 1: Read claimed snapshot in a short transaction.
    with session_scope() as db:
        delivery = (
            db.query(NotificationDelivery)
            .filter(NotificationDelivery.id == delivery_id)
            .first()
        )
        if delivery is None:
            return None
        if delivery.status in TERMINAL_DELIVERY_STATUSES:
            return delivery.status
        if delivery.status != DeliveryStatus.PROCESSING or delivery.lease_owner != worker_id:
            return delivery.status

        event = (
            db.query(NotificationEvent)
            .filter(NotificationEvent.id == delivery.event_id)
            .one()
        )
        snapshot = ProviderRequest(
            event_id=event.id,
            delivery_id=delivery.id,
            user_id=event.user_id,
            channel=delivery.channel,
            recipient=delivery.recipient or "",
            event_type=event.event_type,
            payload=dict(event.payload or {}),
            idempotency_key=f"notif-{event.id}-{delivery.channel}",
            correlation_id=event.correlation_id,
        )
        next_attempt_number = delivery.attempt_count + 1

    token = correlation_id_ctx.set(snapshot.correlation_id)
    try:
        # Step 2: Check delivery rate limit before calling external provider.
        rl_decision = limiter.check_delivery_limit(snapshot.user_id, snapshot.channel)
        if not rl_decision.allowed:
            now = utc_now()
            delay = max(rl_decision.retry_after_seconds, settings.RATE_LIMIT_RETRY_DELAY_SECONDS)
            with session_scope() as db:
                delivery = (
                    db.query(NotificationDelivery)
                    .filter(NotificationDelivery.id == delivery_id)
                    .one()
                )
                if delivery.status in TERMINAL_DELIVERY_STATUSES or delivery.lease_owner != worker_id:
                    return delivery.status

                delivery.attempt_count += 1
                attempt_num = delivery.attempt_count
                delivery.status = DeliveryStatus.RATE_LIMITED
                delivery.next_retry_at = now + timedelta(seconds=delay)
                delivery.lease_owner = None
                delivery.lease_expires_at = None
                delivery.last_error_type = FailureType.RATE_LIMITED
                delivery.last_error_reason = "Per-user per-channel delivery rate limit exceeded"
                delivery.updated_at = now

                _record_attempt_safely(
                    db,
                    DeliveryAttempt(
                        event_id=snapshot.event_id,
                        delivery_id=snapshot.delivery_id,
                        channel=snapshot.channel,
                        provider=None,
                        attempt_number=attempt_num,
                        status="RATE_LIMITED",
                        success=False,
                        failure_type=FailureType.RATE_LIMITED,
                        failure_reason=delivery.last_error_reason,
                        latency_ms=0,
                        created_at=now,
                    ),
                )
                _refresh_event_status(db, snapshot.event_id, now)

            DELIVERY_ATTEMPTS.labels(
                channel=snapshot.channel,
                provider="rate_limiter",
                outcome="rate_limited",
                failure_type=FailureType.RATE_LIMITED.value,
            ).inc()
            DELIVERY_RETRIES.labels(channel=snapshot.channel).inc()
            logger.info(
                "Delivery rate limited; deferred retry scheduled",
                extra={
                    "notification_id": snapshot.event_id,
                    "delivery_id": snapshot.delivery_id,
                    "attempt_number": next_attempt_number,
                    "channel": snapshot.channel,
                    "outcome": "RATE_LIMITED",
                    "error_category": FailureType.RATE_LIMITED.value,
                },
            )
            return DeliveryStatus.RATE_LIMITED

        # Step 3: Execute provider send outside DB transaction (except inapp DB insert).
        start_time = time.monotonic()
        try:
            provider = get_provider(snapshot.channel)
            if breaker.is_open(provider.provider_name):
                raise CircuitOpenError(
                    f"Circuit breaker open for provider {provider.provider_name}",
                    provider_name=provider.provider_name,
                )

            if snapshot.channel == "inapp":
                with session_scope() as provider_db:
                    result = provider.send(snapshot, db=provider_db)
            else:
                result = provider.send(snapshot)

            elapsed_s = time.monotonic() - start_time
            latency_ms = max(result.latency_ms, int(elapsed_s * 1000))
            breaker.record_success(result.provider_name)

            # Step 4a: Persist success in short transaction.
            now = utc_now()
            with session_scope() as db:
                delivery = (
                    db.query(NotificationDelivery)
                    .filter(NotificationDelivery.id == delivery_id)
                    .one()
                )
                if delivery.status in TERMINAL_DELIVERY_STATUSES:
                    return delivery.status

                delivery.attempt_count += 1
                attempt_num = delivery.attempt_count
                delivery.status = DeliveryStatus.DELIVERED
                delivery.provider_name = result.provider_name
                delivery.provider_message_id = result.provider_message_id
                delivery.delivered_at = now
                delivery.next_retry_at = None
                delivery.lease_owner = None
                delivery.lease_expires_at = None
                delivery.last_error_type = None
                delivery.last_error_reason = None
                delivery.updated_at = now

                _record_attempt_safely(
                    db,
                    DeliveryAttempt(
                        event_id=snapshot.event_id,
                        delivery_id=snapshot.delivery_id,
                        channel=snapshot.channel,
                        provider=result.provider_name,
                        attempt_number=attempt_num,
                        status="SUCCEEDED",
                        success=True,
                        provider_message_id=result.provider_message_id,
                        latency_ms=latency_ms,
                        created_at=now,
                    ),
                )
                _refresh_event_status(db, snapshot.event_id, now)

            DELIVERY_ATTEMPTS.labels(
                channel=snapshot.channel,
                provider=result.provider_name,
                outcome="succeeded",
                failure_type="NONE",
            ).inc()
            DELIVERY_LATENCY_SECONDS.labels(
                channel=snapshot.channel,
                provider=result.provider_name,
            ).observe(elapsed_s)
            logger.info(
                "Delivery succeeded",
                extra={
                    "notification_id": snapshot.event_id,
                    "delivery_id": snapshot.delivery_id,
                    "attempt_number": next_attempt_number,
                    "channel": snapshot.channel,
                    "provider": result.provider_name,
                    "duration_ms": latency_ms,
                    "outcome": "DELIVERED",
                },
            )
            return DeliveryStatus.DELIVERED

        except Exception as exc:
            elapsed_s = time.monotonic() - start_time
            latency_ms = int(elapsed_s * 1000)
            failure_type, retryable, provider_name, reason = classify_exception(exc)

            if retryable and failure_type != FailureType.CIRCUIT_OPEN:
                breaker.record_transient_failure(provider_name)

            now = utc_now()
            with session_scope() as db:
                delivery = (
                    db.query(NotificationDelivery)
                    .filter(NotificationDelivery.id == delivery_id)
                    .one()
                )
                if delivery.status in TERMINAL_DELIVERY_STATUSES:
                    return delivery.status

                delivery.attempt_count += 1
                attempt_num = delivery.attempt_count
                delivery.provider_name = provider_name
                delivery.last_error_type = failure_type
                delivery.last_error_reason = reason
                delivery.lease_owner = None
                delivery.lease_expires_at = None
                delivery.updated_at = now

                _record_attempt_safely(
                    db,
                    DeliveryAttempt(
                        event_id=snapshot.event_id,
                        delivery_id=snapshot.delivery_id,
                        channel=snapshot.channel,
                        provider=provider_name,
                        attempt_number=attempt_num,
                        status="FAILED",
                        success=False,
                        failure_type=failure_type,
                        failure_reason=reason,
                        latency_ms=latency_ms,
                        created_at=now,
                    ),
                )

                prior_retryable_failures = _count_retryable_failures(db, delivery.id)
                if not retryable:
                    delivery.status = DeliveryStatus.FAILED
                    delivery.next_retry_at = None
                elif is_retry_budget_exhausted(
                    delivery,
                    now=now,
                    failed_attempts=prior_retryable_failures,
                ):
                    delivery.status = DeliveryStatus.DEAD_LETTERED
                    delivery.next_retry_at = None
                else:
                    delivery.status = DeliveryStatus.RETRYING
                    delivery.next_retry_at = next_retry_timestamp(
                        prior_retryable_failures,
                        now=now,
                    )
                    DELIVERY_RETRIES.labels(channel=snapshot.channel).inc()

                final_status = delivery.status
                _refresh_event_status(db, snapshot.event_id, now)

            DELIVERY_ATTEMPTS.labels(
                channel=snapshot.channel,
                provider=provider_name,
                outcome=final_status.value.lower(),
                failure_type=failure_type.value,
            ).inc()
            DELIVERY_LATENCY_SECONDS.labels(
                channel=snapshot.channel,
                provider=provider_name,
            ).observe(elapsed_s)
            logger.warning(
                "Delivery attempt failed",
                extra={
                    "notification_id": snapshot.event_id,
                    "delivery_id": snapshot.delivery_id,
                    "attempt_number": next_attempt_number,
                    "channel": snapshot.channel,
                    "provider": provider_name,
                    "duration_ms": latency_ms,
                    "outcome": final_status.value,
                    "error_category": failure_type.value,
                },
            )
            return final_status
    finally:
        correlation_id_ctx.reset(token)


def process_event_deliveries(
    event_id: int,
    *,
    worker_id: str | None = None,
    rate_limiter: RateLimiter | None = None,
    circuit_breaker: ProviderCircuitBreaker | None = None,
) -> list[DeliveryStatus | None]:
    """Claim and process all currently due deliveries for a notification event."""
    wid = worker_id or f"worker-{uuid.uuid4().hex[:12]}"
    with session_scope() as db:
        claimed_ids = claim_due_deliveries(db, worker_id=wid, event_id=event_id, limit=50)

    results: list[DeliveryStatus | None] = []
    for delivery_id in claimed_ids:
        results.append(
            process_claimed_delivery(
                delivery_id,
                worker_id=wid,
                rate_limiter=rate_limiter,
                circuit_breaker=circuit_breaker,
            )
        )
    return results


def recover_and_process_due_deliveries(
    *,
    worker_id: str | None = None,
    limit: int = 50,
    rate_limiter: RateLimiter | None = None,
    circuit_breaker: ProviderCircuitBreaker | None = None,
) -> int:
    """Sweep due RETRYING / RATE_LIMITED and lease-expired PROCESSING deliveries."""
    wid = worker_id or f"sweeper-{uuid.uuid4().hex[:12]}"
    with session_scope() as db:
        claimed_ids = claim_due_deliveries(db, worker_id=wid, event_id=None, limit=limit)

    for delivery_id in claimed_ids:
        process_claimed_delivery(
            delivery_id,
            worker_id=wid,
            rate_limiter=rate_limiter,
            circuit_breaker=circuit_breaker,
        )
    return len(claimed_ids)
