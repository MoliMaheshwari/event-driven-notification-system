# Operational Runbook

## 1. Deployment Migrations

Run Alembic migrations before starting or rolling API/worker containers:

```bash
alembic upgrade head
```

In Docker Compose, the `migrate` service executes `alembic upgrade head` and must exit `0` before `api`, `worker`, `beat`, and `outbox-dispatcher` start.

## 2. PostgreSQL Backup & Restore

### Backup (`pg_dump`)

```bash
pg_dump \
  --format=custom \
  --no-owner \
  --no-acl \
  --file="notifications_$(date -u +%Y%m%dT%H%M%SZ).dump" \
  "$DATABASE_URL"
```

### Restore (`pg_restore`) and Verification

Restore into a clean target database and verify row counts and Alembic revision:

```bash
createdb notifications_restore
pg_restore \
  --dbname="postgresql://postgres:postgres@localhost:5432/notifications_restore" \
  --no-owner \
  --no-acl \
  --single-transaction \
  notifications_YYYYMMDDTHHMMSSZ.dump

DATABASE_URL="postgresql://postgres:postgres@localhost:5432/notifications_restore" alembic current
psql "$DATABASE_URL_RESTORE" -c "SELECT status, count(*) FROM notification_events GROUP BY status;"
```

Recommended schedule: daily automated `pg_dump` backups with weekly automated restore verification into a staging database.

## 3. Incident Recovery Procedures

### A. Redis Outage / Broker Disconnection
- **Symptom**: `GET /health/ready` returns `503` (`redis.healthy=false`); `outbox_events` backlog grows in `PENDING` state.
- **Impact**: Accepted notifications remain durably stored in PostgreSQL (`notification_events`, `notification_deliveries`, `outbox_events`).
- **Recovery**:
  1. Restore Redis service health.
  2. `outbox-dispatcher` automatically retries `PENDING` outbox rows with exponential backoff.
  3. For any rows that exhausted `OUTBOX_MAX_PUBLISH_ATTEMPTS` (`status = FAILED`), trigger:
     `POST /api/v1/admin/outbox/recover` (admin credential required).

### B. Dead-Lettered Deliveries
- **Symptom**: `notification_deliveries` reach `DEAD_LETTERED` after exhausting `DELIVERY_MAX_RETRIES` or `DELIVERY_MAX_RETRY_AGE_SECONDS`.
- **Recovery**:
  1. Inspect failed records via `GET /api/v1/admin/dead-letters` and per-attempt history via `GET /api/v1/notifications/{id}/attempts`.
  2. Fix downstream provider configuration or wait for provider outage recovery.
  3. Trigger audited replay via `POST /api/v1/notifications/{id}/retry` with a `reason`.
  4. Verify audit entries via `GET /api/v1/admin/audits?event_id={id}`.

### C. Crashed Worker / Stuck `PROCESSING` Deliveries
- **Symptom**: Deliveries remain in `PROCESSING` after a worker process is killed (`SIGKILL` / OOM).
- **Recovery**:
  - Automatic: Celery Beat (`tasks.sweep_due_deliveries` every 15s) and `outbox-dispatcher` reclaim any `PROCESSING` row whose `lease_expires_at < now()`.
  - Manual immediate sweep: `POST /api/v1/admin/deliveries/recover-stuck`.

### D. Data Retention & Cleanup
- `tasks.cleanup_old_records` runs daily via Celery Beat (configurable `RETENTION_DAYS`, default 30 days) to purge expired `revoked_tokens` and old `PUBLISHED` `outbox_events`.
- `delivery_attempts` use `ON DELETE RESTRICT` to preserve audit integrity; archive historical `notification_events` / `delivery_attempts` partitions before pruning if long-term storage limits apply.
