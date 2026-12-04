import os

import pytest
import redis

from app.services.rate_limit_service import RateLimiter


@pytest.mark.skipif(
    os.environ.get("RUN_EXTERNAL_INTEGRATION") != "1",
    reason="Set RUN_EXTERNAL_INTEGRATION=1 with PostgreSQL & Redis running",
)
def test_real_postgres_and_redis_end_to_end(client, db_session, user_headers, admin_headers):
    redis_url = os.environ.get("TEST_REDIS_URL", "redis://localhost:6379/0")
    real_redis = redis.Redis.from_url(redis_url, decode_responses=True)
    real_redis.flushdb()

    resp = client.post(
        "/api/v1/notifications",
        headers=user_headers,
        json={
            "event_type": "ci.smoke",
            "payload": {"subject": "CI", "title": "CI", "message": "Real Postgres + Redis"},
            "channels": ["email", "inapp"],
            "recipients": {"email": "ci@example.com"},
            "idempotency_key": "ci-e2e-1",
        },
    )
    assert resp.status_code == 202
    event_id = resp.json()["event_id"]

    from app.services.delivery_service import process_event_deliveries

    limiter = RateLimiter(redis_client=real_redis)
    results = process_event_deliveries(event_id, rate_limiter=limiter)
    assert all(s.value == "DELIVERED" for s in results)
    assert client.get("/health/ready").status_code == 200
    assert client.get("/api/v1/stats", headers=admin_headers).json()["events_completed"] >= 1
