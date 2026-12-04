from app.config import settings
from app.services.rate_limit_service import RateLimiter


def test_atomic_rate_limiter_separates_ingest_and_delivery_quotas(fake_redis, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_EMAIL_PER_USER", 3)
    monkeypatch.setattr(settings, "RATE_LIMIT_INGEST_PER_USER", 5)
    monkeypatch.setattr(settings, "RATE_LIMIT_WINDOW_SECONDS", 60)

    limiter = RateLimiter(redis_client=fake_redis)

    for _ in range(3):
        assert limiter.check_delivery_limit("u1", "email").allowed is True
    blocked = limiter.check_delivery_limit("u1", "email")
    assert blocked.allowed is False
    assert blocked.retry_after_seconds > 0

    # TTL must be set atomically by the Lua script
    ttl = fake_redis.ttl("ratelimit:delivery:u1:email")
    assert 0 < ttl <= 60

    # Ingestion quota is independent of delivery quota
    for _ in range(5):
        assert limiter.check_ingest_limit("u1").allowed is True
    assert limiter.check_ingest_limit("u1").allowed is False
