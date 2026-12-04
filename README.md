# Notification Service

A production-minded, modular-monolith notification delivery service built with **FastAPI**, **PostgreSQL**, **Redis**, and **Celery**. Designed for durable asynchronous processing, per-channel delivery isolation, concurrency-safe worker leases, idempotent API ingestion, and operational observability.

---

## 1. Project Overview

The service accepts multi-channel notification requests over an authenticated HTTP API, persists events, channel deliveries, and transactional outbox records atomically in PostgreSQL, and dispatches per-channel work through Redis and Celery workers.

### Implemented vs. Mocked / Unsupported Providers
- **Email (`email`)**: **Implemented** — configurable `mock` (`MockEmailProvider`) or live SMTP (`SMTPEmailProvider`) with TLS, explicit recipient validation, connection/send timeouts, and SMTP 4xx/5xx error classification.
- **In-App (`inapp`)**: **Implemented** — persistent PostgreSQL `inapp_notifications` inbox with idempotent insertion (`delivery_id` unique constraint) and user inbox read APIs.
- **Push (`push`)**: **Explicitly Unsupported by default** — returns `UNSUPPORTED_CHANNEL` (`FAILED`, non-retryable) when `PUSH_PROVIDER_ENABLED=false` (no live FCM/APNs provider is bundled). Setting `PUSH_PROVIDER_ENABLED=true` enables a local mock adapter for testing only.

---

## 2. Architecture Diagram

```mermaid
flowchart LR
    Client["Client / Service"] -->|"X-API-Key / Bearer JWT"| API["FastAPI API\n(Auth · Validation · Idempotency · Ingest Rate Limit)"]
    API -->|"Single ACID Tx:\nEvent + Deliveries + Outbox"| PG[("PostgreSQL")]
    Outbox["Outbox Dispatcher\n(FOR UPDATE SKIP LOCKED)"] -->|"Poll PENDING / Expired Leases"| PG
    Outbox -->|"Publish Task"| Redis[("Redis\n(Broker · Rate Limits · Circuit Breaker)")]
    Redis --> Worker["Celery Workers + Beat\n(Atomic Claim + Lease · Retries · Sweeper)"]
    Worker -->|"Claim / Persist Result"| PG
    Worker --> Email["SMTP / Mock Email"]
    Worker --> InApp["In-App Inbox (PostgreSQL)"]
    Worker --> Push["Push (Unsupported / Mock)"]
    API -->|"/metrics"| Prom["Prometheus + Alerts"] --> Graf["Grafana Dashboard"]
```

---

## 3. Technology Stack

- **API**: FastAPI, Pydantic v2, Uvicorn
- **Database & Migrations**: PostgreSQL 16, SQLAlchemy 2.0, Alembic
- **Queue & Coordination**: Redis 7, Celery 5 (with Beat periodic sweeper)
- **Auth**: SHA-256 hashed revocable API keys + HS256 JWT bearer tokens with JTI revocation
- **Observability**: Structured JSON logging (secret redaction + `X-Correlation-ID`), Prometheus `/metrics`, Grafana dashboard & alert rules
- **Testing & Quality**: Pytest, Fakeredis, Ruff, Mypy, Locust, k6, GitHub Actions

---

## 4. Database Schema

Core tables managed exclusively via Alembic (`migrations/versions/0001_database_foundation.py`):

| Table | Responsibility | Key Constraints |
|---|---|---|
| `notification_events` | Accepted notification request & aggregated status | `UNIQUE (user_id, idempotency_key)` |
| `notification_deliveries` | Per-channel current state, lease, retry schedule | `UNIQUE (event_id, channel)` |
| `delivery_attempts` | Immutable append-only attempt history | `UNIQUE (delivery_id, attempt_number)`, `ON DELETE RESTRICT` |
| `outbox_events` | Durable tasks waiting for Celery publication | `UNIQUE (notification_event_id, event_type)` |
| `inapp_notifications` | Persistent user inbox items | `UNIQUE (delivery_id)` |
| `manual_retry_audits` | Audit trail for manual retry actions | FK to `notification_events` & `notification_deliveries` |
| `api_keys` / `revoked_tokens` | Hashed API keys and revoked JWT JTIs | `UNIQUE (key_hash)`, `UNIQUE (jti)` |

---

## 5. Notification Lifecycle

- **Delivery states (`NotificationDelivery.status`)**:
  `PENDING` → `PROCESSING` → (`DELIVERED` | `RETRYING` | `RATE_LIMITED` | `FAILED` | `DEAD_LETTERED`)
- **Event states (`NotificationEvent.status`)** (aggregated from all channel deliveries, never blindly marked complete when a Celery task exits):
  - Any channel in `{PENDING, PROCESSING, RETRYING, RATE_LIMITED}` → `PROCESSING`
  - All channels `DELIVERED` → `COMPLETED`
  - Mix of `DELIVERED` and `{FAILED, DEAD_LETTERED}` → `PARTIALLY_FAILED`
  - All channels in `{FAILED, DEAD_LETTERED}` → `FAILED`

---

## 6. Delivery Guarantees and Limitations

- **At-least-once internal processing & delivery**: Accepted notifications are committed atomically to PostgreSQL before returning `202 Accepted` and survive Redis or worker crashes.
- **No false exactly-once claim across external providers**: If an external SMTP server accepts a message and the worker crashes before persisting `DELIVERED`, reclaiming the expired lease may send that email again. Mitigation: provider-side `Message-ID` / `X-Idempotency-Key` headers on SMTP, and strict `UNIQUE (delivery_id)` idempotency on In-App inbox inserts.

---

## 7. Idempotency Behaviour

- Idempotency keys are scoped per authenticated user/tenant via `UNIQUE (user_id, idempotency_key)`.
- A canonical SHA-256 `request_hash` (`event_type`, `payload`, sorted `channels`, `recipients`) is persisted on creation.
- **Same `(user_id, idempotency_key)` + same `request_hash`** → returns the original event (`idempotent_replay: true`), creates no duplicate deliveries or outbox entries, and does not re-enqueue completed events.
- **Same `(user_id, idempotency_key)` + different `request_hash`** → returns `409 Conflict`.
- Concurrent race conditions are enforced at the database constraint level (`IntegrityError` recovery).

---

## 8. Retry, Backoff, Circuit Breaker & Rate Limiting

- **Per-channel isolation**: Each channel is processed and retried independently. Completed channels (`DELIVERED`) are never retried when a sibling channel fails.
- **Retry policy**: Exponential backoff with equal jitter (`DELIVERY_BASE_BACKOFF_SECONDS`, capped at `DELIVERY_MAX_BACKOFF_SECONDS`) up to `DELIVERY_MAX_RETRIES` or `DELIVERY_MAX_RETRY_AGE_SECONDS`, after which deliveries transition to `DEAD_LETTERED`.
- **Error classification**: Timeouts (`PROVIDER_TIMEOUT`) and 4xx/transport errors (`PROVIDER_ERROR`) retry; invalid recipients, auth failures (`535`), 5xx permanent errors (`PERMANENT_ERROR`), and unsupported channels (`UNSUPPORTED_CHANNEL`) immediately transition to terminal `FAILED`.
- **Circuit breaker**: Trips open per provider after `CIRCUIT_BREAKER_FAILURE_THRESHOLD` consecutive transient failures for `CIRCUIT_BREAKER_RECOVERY_SECONDS`.
- **Rate limiting**: Atomic Redis Lua fixed-window counters (`MULTI/EXEC` fallback if Lua unavailable) separate API ingestion limits (`429 Too Many Requests`) from per-user per-channel delivery limits (deferred `RATE_LIMITED` retry without exhausting provider failure retries).

---

## 9. Transactional Outbox Design

1. `POST /api/v1/notifications` inserts `NotificationEvent`, `NotificationDelivery` rows, and `OutboxEvent (PENDING)` in a single PostgreSQL transaction.
2. The independent `outbox-dispatcher` (`python -m app.workers.outbox`) claims batches (`PENDING` or expired `PUBLISHING` leases), commits the `PUBLISHING` lease, publishes `tasks.deliver_notification` to Celery, and marks `PUBLISHED` only after broker acknowledgement.
3. If Redis is unavailable, `OutboxEvent` returns to `PENDING` with exponential backoff (`next_attempt_at`) and recovers automatically once Redis returns.

---

## 10. Concurrency Handling

- **Atomic delivery claiming**: Workers claim due deliveries (`PENDING`, due `RETRYING`/`RATE_LIMITED`, or `PROCESSING` with expired `lease_expires_at`) using `FOR UPDATE SKIP LOCKED` on PostgreSQL (and conditional atomic `UPDATE` fallback on SQLite).
- **Short transactions**: Workers commit the `PROCESSING` lease, release the DB connection while calling external providers, and open a short transaction to record the immutable `DeliveryAttempt` and updated `NotificationDelivery` state.
- **Duplicate task safety**: `UNIQUE (delivery_id, attempt_number)` and terminal-state guards ensure duplicate Celery dispatches are harmless.

---

## 11. Authentication and Security

- Caller identity (`user_id`, `role`) is derived strictly from verified credentials—never trusted from client request bodies.
- Supports **API Keys** (`X-API-Key`, stored as SHA-256 hashes in `api_keys` or `BOOTSTRAP_API_KEYS`) and **scoped HS256 JWT Bearer tokens** (`Authorization: Bearer ...` with JTI revocation in `revoked_tokens`).
- Resource ownership enforced on notification retrieval, attempt history, manual retries, and inbox reads/updates (`403 Forbidden` on cross-tenant access).
- `/api/v1/stats*`, `/api/v1/admin/*`, and `/api/v1/auth/api-keys*` require `role == "admin"`.
- Request body size limits (`MAX_REQUEST_BODY_BYTES`, `413`), payload size limits (`MAX_PAYLOAD_BYTES`), and sensitive-key log redaction are enforced.

---

## 12. API Documentation & Example Requests

| Method & Path | Auth | Description |
|---|---|---|
| `POST /api/v1/auth/token` | User / Admin | Exchange API key for JWT bearer token |
| `POST /api/v1/auth/revoke` | JWT | Revoke current bearer token |
| `POST /api/v1/auth/api-keys` | Admin | Create revocable API key |
| `DELETE /api/v1/auth/api-keys/{id}` | Admin | Revoke an API key |
| `POST /api/v1/notifications` | User / Admin | Submit notification (`202 Accepted`) |
| `GET /api/v1/notifications` | User / Admin | Paginated notification history |
| `GET /api/v1/notifications/{id}` | Owner / Admin | Event + per-channel delivery status |
| `GET /api/v1/notifications/{id}/attempts` | Owner / Admin | Append-only delivery attempts |
| `POST /api/v1/notifications/{id}/retry` | Owner / Admin | Audited manual retry of failed channels |
| `GET /api/v1/inbox` | User / Admin | Paginated in-app notifications |
| `POST /api/v1/inbox/{id}/read` | Owner | Mark in-app notification as read |
| `GET /api/v1/stats`, `/failures`, `/latency` | Admin | Operational & p50/p95/p99 latency stats |
| `GET /api/v1/admin/dead-letters`, `/outbox`, `/audits`, `/workers/health` | Admin | Dead-letter, outbox, audit & worker inspection |
| `POST /api/v1/admin/outbox/recover`, `/deliveries/recover-stuck` | Admin | Operational recovery triggers |
| `GET /health/live`, `GET /health/ready`, `GET /metrics` | Public | Liveness, readiness (503 on outage), Prometheus |

Example submission:

```bash
curl -X POST http://localhost:8000/api/v1/notifications \
  -H "X-API-Key: nsk_your_key" \
  -H "Content-Type: application/json" \
  -d '{
    "event_type": "order.confirmed",
    "payload": {
      "subject": "Order #1042 Confirmed",
      "title": "Order #1042 Confirmed",
      "message": "Your order has been confirmed."
    },
    "channels": ["email", "inapp"],
    "recipients": {"email": "customer@example.com"},
    "idempotency_key": "order-1042-confirmed"
  }'
```

---

## 13. Local Setup

```bash
python -m venv venv
# Windows: .\venv\Scripts\activate
# Linux/macOS: source venv/bin/activate
pip install -r requirements-dev.txt
cp .env.example .env
# Edit .env with local PostgreSQL, Redis, and optional BOOTSTRAP_API_KEYS

alembic upgrade head
uvicorn app.main:app --reload
celery -A app.workers.celery_app worker --loglevel=info -Q notifications
celery -A app.workers.celery_app beat --loglevel=info
python -m app.workers.outbox
```

---

## 14. Docker Setup

```bash
docker compose up --build
```

Services started:
- `postgres` (PostgreSQL 16 with persistent volume & healthcheck)
- `redis` (Redis 7 with AOF persistence & healthcheck)
- `migrate` (runs `alembic upgrade head`)
- `api` (FastAPI on `:8000`)
- `worker` & `beat` (Celery worker + periodic sweeper/cleanup)
- `outbox-dispatcher` (standalone transactional outbox publisher)
- `prometheus` (`:9090`) & `grafana` (`:3000`, pre-provisioned dashboard)

---

## 15. Testing Instructions

```bash
# Unit, API, concurrency, and failure-injection tests (SQLite + Fakeredis)
pytest -v

# Full integration against real PostgreSQL and Redis
RUN_EXTERNAL_INTEGRATION=1 \
TEST_DATABASE_URL=postgresql://postgres:postgres@localhost:5432/notifications_test \
TEST_REDIS_URL=redis://localhost:6379/0 \
pytest -v

# Lint & static type check
ruff check .
mypy app
```

Load tests (`loadtests/locustfile.py` and `loadtests/k6_load.js`):
```bash
LOADTEST_JWT="<token>" locust -f loadtests/locustfile.py --headless -u 50 -r 10 -t 60s --host http://localhost:8000
```

---

## 16. Monitoring and Metrics

Prometheus scrapes `GET /metrics` (`docker/prometheus.yml`) and evaluates `docker/alerts.yml` for:
- `NotificationApiDown`
- `HighProviderFailureRate`
- `OutboxDispatchErrors`
- `ExcessiveDeliveryLatencyP95`
- `ProviderCircuitBreakerOpen`

Grafana auto-provisions the Prometheus datasource and `Notification Service Overview` dashboard (`docker/grafana/dashboards/notifications.json`).

---

## 17. Deployment Instructions

1. Provision managed PostgreSQL and Redis instances and set environment secrets in your platform's secret manager (`DATABASE_URL`, `REDIS_URL`, `JWT_SECRET_KEY` >= 32 chars, `APP_ENV=production`, `SMTP_*` if using `EMAIL_PROVIDER=smtp`).
2. Run database migrations as a pre-deploy step: `alembic upgrade head`.
3. Deploy separate processes from the built container image:
   - Web API: `uvicorn app.main:app --host 0.0.0.0 --port 8000`
   - Celery Worker: `celery -A app.workers.celery_app worker -Q notifications --loglevel=info`
   - Celery Beat (single instance): `celery -A app.workers.celery_app beat --loglevel=info`
   - Outbox Dispatcher: `python -m app.workers.outbox`
4. See [docs/runbook.md](docs/runbook.md) for `pg_dump` / `pg_restore` backup verification and incident recovery procedures.

---

## 18. Known Limitations

- **External exactly-once**: Delivery across third-party SMTP providers is at-least-once when worker crashes occur after provider acceptance and before DB commit.
- **Push channel**: Intentionally left unsupported (`UNSUPPORTED_CHANNEL`) unless `PUSH_PROVIDER_ENABLED=true` (mock mode) until a concrete FCM/APNs integration is configured.
- **Single-region modular monolith**: Designed for PostgreSQL + Redis + Celery without Kafka or Kubernetes; high-scale multi-million/min fan-out would later require partitioning `delivery_attempts` and dedicated channel worker pools.
