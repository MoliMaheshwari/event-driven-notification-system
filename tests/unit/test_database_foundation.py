from alembic import command
from alembic.config import Config

import app.models  # noqa: F401
from app.database import Base


def test_database_foundation_has_all_core_tables_and_constraints():
    tables = Base.metadata.tables
    expected = {
        "notification_events",
        "notification_deliveries",
        "delivery_attempts",
        "outbox_events",
        "inapp_notifications",
        "manual_retry_audits",
        "api_keys",
        "revoked_tokens",
    }
    assert expected <= set(tables)

    assert any(
        c.name == "uq_notification_event_user_idempotency"
        for c in tables["notification_events"].constraints
    )
    assert any(
        c.name == "uq_notification_delivery_event_channel"
        for c in tables["notification_deliveries"].constraints
    )
    assert any(
        c.name == "uq_delivery_attempt_number_by_delivery"
        for c in tables["delivery_attempts"].constraints
    )
    assert any(
        c.name == "uq_outbox_event_identity"
        for c in tables["outbox_events"].constraints
    )
    assert any(
        c.name == "uq_inapp_notification_delivery"
        for c in tables["inapp_notifications"].constraints
    )


def test_alembic_upgrade_downgrade_roundtrip(tmp_path):
    db_path = tmp_path / "alembic_roundtrip.db"
    cfg = Config("alembic.ini")
    cfg.set_main_option("sqlalchemy.url", f"sqlite:///{db_path}")

    command.upgrade(cfg, "head")
    command.downgrade(cfg, "base")
    command.upgrade(cfg, "head")
