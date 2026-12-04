from __future__ import annotations

import os
from collections.abc import Generator

import fakeredis
import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine, event
from sqlalchemy.orm import sessionmaker

import app.database as db_module
import app.models  # noqa: F401
from app.api.notifications import get_rate_limiter
from app.config import settings
from app.database import Base
from app.main import create_app
from app.security import create_access_token, create_api_key_record
from app.services.rate_limit_service import RateLimiter


@pytest.fixture(scope="function")
def fake_redis() -> fakeredis.FakeRedis:
    server = fakeredis.FakeServer()
    return fakeredis.FakeRedis(server=server, decode_responses=True)


@pytest.fixture(scope="function")
def db_session(tmp_path, monkeypatch) -> Generator:
    """Provide an isolated SQLite (or external Postgres) database per test."""
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "mock")
    monkeypatch.setattr(settings, "PUSH_PROVIDER_ENABLED", False)
    external_url = os.environ.get("TEST_DATABASE_URL")
    if external_url:
        test_engine = db_module.create_db_engine(external_url)
    else:
        db_file = tmp_path / "test_notifications.db"
        test_engine = create_engine(
            f"sqlite:///{db_file}",
            connect_args={"check_same_thread": False},
        )

        @event.listens_for(test_engine, "connect")
        def _fk_on(dbapi_conn, _rec):
            cur = dbapi_conn.cursor()
            cur.execute("PRAGMA foreign_keys=ON")
            cur.close()

    TestSessionLocal = sessionmaker(
        bind=test_engine,
        autoflush=False,
        expire_on_commit=False,
    )
    monkeypatch.setattr(db_module, "engine", test_engine)
    monkeypatch.setattr(db_module, "SessionLocal", TestSessionLocal)

    Base.metadata.drop_all(bind=test_engine)
    Base.metadata.create_all(bind=test_engine)

    session = TestSessionLocal()
    try:
        yield session
    finally:
        session.close()
        Base.metadata.drop_all(bind=test_engine)
        test_engine.dispose()


@pytest.fixture(scope="function")
def client(db_session, fake_redis, monkeypatch) -> Generator[TestClient, None, None]:
    monkeypatch.setattr(settings, "AUTH_ENABLED", True)
    monkeypatch.setattr(settings, "EMAIL_PROVIDER", "mock")
    monkeypatch.setattr(settings, "PUSH_PROVIDER_ENABLED", False)

    application = create_app()
    limiter = RateLimiter(redis_client=fake_redis)
    application.dependency_overrides[get_rate_limiter] = lambda: limiter

    with TestClient(application) as test_client:
        yield test_client


@pytest.fixture
def user_headers() -> dict[str, str]:
    token = create_access_token(user_id="user-alice", role="user")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def other_user_headers() -> dict[str, str]:
    token = create_access_token(user_id="user-bob", role="user")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def admin_headers() -> dict[str, str]:
    token = create_access_token(user_id="admin-1", role="admin")
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture
def user_api_key(db_session) -> str:
    _record, raw_key = create_api_key_record(
        db_session,
        owner_id="svc-orders",
        name="orders-service",
        role="user",
    )
    return raw_key
