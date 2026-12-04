from __future__ import annotations

from prometheus_client import (
    CONTENT_TYPE_LATEST,
    CollectorRegistry,
    Counter,
    Gauge,
    Histogram,
    generate_latest,
)

REGISTRY = CollectorRegistry(auto_describe=True)

NOTIFICATIONS_ACCEPTED = Counter(
    "notifications_accepted_total",
    "Total notifications accepted by the ingestion API",
    ["event_type"],
    registry=REGISTRY,
)

NOTIFICATIONS_TERMINAL = Counter(
    "notifications_terminal_total",
    "Total notifications reaching a terminal event status",
    ["status"],
    registry=REGISTRY,
)

DELIVERY_ATTEMPTS = Counter(
    "delivery_attempts_total",
    "Total channel delivery attempts",
    ["channel", "provider", "outcome", "failure_type"],
    registry=REGISTRY,
)

DELIVERY_RETRIES = Counter(
    "delivery_retries_total",
    "Total channel delivery retries scheduled",
    ["channel"],
    registry=REGISTRY,
)

DELIVERY_LATENCY_SECONDS = Histogram(
    "delivery_latency_seconds",
    "Channel delivery provider call latency in seconds",
    ["channel", "provider"],
    buckets=(0.01, 0.05, 0.1, 0.25, 0.5, 1.0, 2.5, 5.0, 10.0, 30.0),
    registry=REGISTRY,
)

RATE_LIMIT_REJECTIONS = Counter(
    "rate_limit_rejections_total",
    "Total rate-limit rejections by scope and channel",
    ["scope", "channel"],
    registry=REGISTRY,
)

OUTBOX_DISPATCH_TOTAL = Counter(
    "outbox_dispatch_total",
    "Total outbox dispatch outcomes",
    ["outcome"],
    registry=REGISTRY,
)

CIRCUIT_BREAKER_STATE = Gauge(
    "provider_circuit_breaker_open",
    "1 when provider circuit breaker is open, 0 when closed",
    ["provider"],
    registry=REGISTRY,
)

HTTP_REQUESTS_TOTAL = Counter(
    "http_requests_total",
    "Total HTTP requests served",
    ["method", "path", "status_code"],
    registry=REGISTRY,
)


def render_prometheus_metrics() -> tuple[bytes, str]:
    return generate_latest(REGISTRY), CONTENT_TYPE_LATEST
