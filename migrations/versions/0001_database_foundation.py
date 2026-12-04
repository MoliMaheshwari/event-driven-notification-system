"""Create the complete notification service database schema.

Revision ID: 0001_database_foundation
Revises:
"""
from alembic import op
import sqlalchemy as sa
from sqlalchemy.dialects import postgresql

revision = "0001_database_foundation"
down_revision = None
branch_labels = None
depends_on = None

event_status = postgresql.ENUM(
    "PENDING",
    "PROCESSING",
    "COMPLETED",
    "PARTIALLY_FAILED",
    "FAILED",
    name="event_status",
    create_type=False,
)
delivery_status = postgresql.ENUM(
    "PENDING",
    "PROCESSING",
    "RETRYING",
    "RATE_LIMITED",
    "DELIVERED",
    "FAILED",
    "DEAD_LETTERED",
    name="delivery_status",
    create_type=False,
)
failure_type = postgresql.ENUM(
    "RATE_LIMITED",
    "PROVIDER_ERROR",
    "PROVIDER_TIMEOUT",
    "PERMANENT_ERROR",
    "UNSUPPORTED_CHANNEL",
    "CIRCUIT_OPEN",
    "UNKNOWN",
    name="failure_type",
    create_type=False,
)
outbox_status = postgresql.ENUM(
    "PENDING",
    "PUBLISHING",
    "PUBLISHED",
    "FAILED",
    name="outbox_status",
    create_type=False,
)


def upgrade():
    bind = op.get_bind()
    sa.Enum(
        "PENDING", "PROCESSING", "COMPLETED", "PARTIALLY_FAILED", "FAILED",
        name="event_status",
    ).create(bind, checkfirst=True)
    sa.Enum(
        "PENDING", "PROCESSING", "RETRYING", "RATE_LIMITED", "DELIVERED", "FAILED", "DEAD_LETTERED",
        name="delivery_status",
    ).create(bind, checkfirst=True)
    sa.Enum(
        "RATE_LIMITED", "PROVIDER_ERROR", "PROVIDER_TIMEOUT", "PERMANENT_ERROR",
        "UNSUPPORTED_CHANNEL", "CIRCUIT_OPEN", "UNKNOWN",
        name="failure_type",
    ).create(bind, checkfirst=True)
    sa.Enum(
        "PENDING", "PUBLISHING", "PUBLISHED", "FAILED",
        name="outbox_status",
    ).create(bind, checkfirst=True)

    op.create_table(
        "notification_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("event_type", sa.String(length=128), nullable=False),
        sa.Column("payload", sa.JSON(), nullable=False),
        sa.Column("channels", sa.JSON(), nullable=False),
        sa.Column("recipients", sa.JSON(), nullable=False),
        sa.Column("idempotency_key", sa.String(length=128), nullable=False),
        sa.Column("request_hash", sa.String(length=64), nullable=False),
        sa.Column("status", event_status, nullable=False, server_default="PENDING"),
        sa.Column("correlation_id", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("user_id", "idempotency_key", name="uq_notification_event_user_idempotency"),
    )
    op.create_index("ix_notification_events_user_created", "notification_events", ["user_id", "created_at"])
    op.create_index("ix_notification_events_status_created", "notification_events", ["status", "created_at"])

    op.create_table(
        "notification_deliveries",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("notification_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("recipient", sa.String(length=320), nullable=True),
        sa.Column("status", delivery_status, nullable=False, server_default="PENDING"),
        sa.Column("attempt_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_retry_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_owner", sa.String(length=128), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("provider_name", sa.String(length=64), nullable=True),
        sa.Column("provider_message_id", sa.String(length=255), nullable=True),
        sa.Column("last_error_type", failure_type, nullable=True),
        sa.Column("last_error_reason", sa.String(length=1024), nullable=True),
        sa.Column("delivered_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("event_id", "channel", name="uq_notification_delivery_event_channel"),
    )
    op.create_index("ix_notification_deliveries_status_retry", "notification_deliveries", ["status", "next_retry_at"])
    op.create_index("ix_notification_deliveries_lease", "notification_deliveries", ["status", "lease_expires_at"])
    op.create_index("ix_notification_deliveries_event_id", "notification_deliveries", ["event_id"])
    op.create_index("ix_notification_deliveries_created_at", "notification_deliveries", ["created_at"])

    op.create_table(
        "delivery_attempts",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("notification_events.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("delivery_id", sa.Integer(), sa.ForeignKey("notification_deliveries.id", ondelete="RESTRICT"), nullable=False),
        sa.Column("channel", sa.String(length=32), nullable=False),
        sa.Column("provider", sa.String(length=64), nullable=True),
        sa.Column("attempt_number", sa.Integer(), nullable=False),
        sa.Column("status", sa.String(length=32), nullable=False),
        sa.Column("success", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("failure_type", failure_type, nullable=True),
        sa.Column("failure_reason", sa.String(length=1024), nullable=True),
        sa.Column("provider_message_id", sa.String(length=255), nullable=True),
        sa.Column("latency_ms", sa.Integer(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("delivery_id", "attempt_number", name="uq_delivery_attempt_number_by_delivery"),
    )
    op.create_index("ix_delivery_attempts_event_id", "delivery_attempts", ["event_id"])
    op.create_index("ix_delivery_attempts_delivery_id", "delivery_attempts", ["delivery_id"])
    op.create_index("ix_delivery_attempts_created_at", "delivery_attempts", ["created_at"])

    op.create_table(
        "outbox_events",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("notification_event_id", sa.Integer(), sa.ForeignKey("notification_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("event_type", sa.String(length=64), nullable=False, server_default="notification.accepted"),
        sa.Column("status", outbox_status, nullable=False, server_default="PENDING"),
        sa.Column("publish_attempts", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("next_attempt_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_error", sa.String(length=1024), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.Column("published_at", sa.DateTime(timezone=True), nullable=True),
        sa.UniqueConstraint("notification_event_id", "event_type", name="uq_outbox_event_identity"),
    )
    op.create_index("ix_outbox_events_status_created", "outbox_events", ["status", "created_at"])
    op.create_index("ix_outbox_events_notification_event_id", "outbox_events", ["notification_event_id"])
    op.create_index("ix_outbox_events_lease", "outbox_events", ["status", "lease_expires_at"])

    op.create_table(
        "inapp_notifications",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("user_id", sa.String(length=128), nullable=False),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("notification_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("delivery_id", sa.Integer(), sa.ForeignKey("notification_deliveries.id", ondelete="CASCADE"), nullable=False),
        sa.Column("title", sa.String(length=255), nullable=False),
        sa.Column("body", sa.Text(), nullable=False),
        sa.Column("data", sa.JSON(), nullable=False),
        sa.Column("is_read", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("read_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("delivery_id", name="uq_inapp_notification_delivery"),
    )
    op.create_index("ix_inapp_notifications_user_read_created", "inapp_notifications", ["user_id", "is_read", "created_at"])

    op.create_table(
        "manual_retry_audits",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("event_id", sa.Integer(), sa.ForeignKey("notification_events.id", ondelete="CASCADE"), nullable=False),
        sa.Column("delivery_id", sa.Integer(), sa.ForeignKey("notification_deliveries.id", ondelete="CASCADE"), nullable=True),
        sa.Column("actor_id", sa.String(length=128), nullable=False),
        sa.Column("actor_role", sa.String(length=32), nullable=False),
        sa.Column("reason", sa.String(length=512), nullable=True),
        sa.Column("previous_status", sa.String(length=32), nullable=False),
        sa.Column("new_status", sa.String(length=32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
    )
    op.create_index("ix_manual_retry_audits_event_id", "manual_retry_audits", ["event_id"])
    op.create_index("ix_manual_retry_audits_created_at", "manual_retry_audits", ["created_at"])

    op.create_table(
        "api_keys",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("key_prefix", sa.String(length=16), nullable=False),
        sa.Column("key_hash", sa.String(length=64), nullable=False),
        sa.Column("owner_id", sa.String(length=128), nullable=False),
        sa.Column("role", sa.String(length=32), nullable=False, server_default="user"),
        sa.Column("name", sa.String(length=128), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("key_hash", name="uq_api_keys_key_hash"),
    )
    op.create_index("ix_api_keys_key_prefix", "api_keys", ["key_prefix"])
    op.create_index("ix_api_keys_owner_id", "api_keys", ["owner_id"])

    op.create_table(
        "revoked_tokens",
        sa.Column("id", sa.Integer(), primary_key=True),
        sa.Column("jti", sa.String(length=64), nullable=False),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=False, server_default=sa.func.now()),
        sa.UniqueConstraint("jti", name="uq_revoked_tokens_jti"),
    )
    op.create_index("ix_revoked_tokens_expires_at", "revoked_tokens", ["expires_at"])


def downgrade():
    op.drop_index("ix_revoked_tokens_expires_at", table_name="revoked_tokens")
    op.drop_table("revoked_tokens")
    op.drop_index("ix_api_keys_owner_id", table_name="api_keys")
    op.drop_index("ix_api_keys_key_prefix", table_name="api_keys")
    op.drop_table("api_keys")
    op.drop_index("ix_manual_retry_audits_created_at", table_name="manual_retry_audits")
    op.drop_index("ix_manual_retry_audits_event_id", table_name="manual_retry_audits")
    op.drop_table("manual_retry_audits")
    op.drop_index("ix_inapp_notifications_user_read_created", table_name="inapp_notifications")
    op.drop_table("inapp_notifications")
    op.drop_index("ix_outbox_events_lease", table_name="outbox_events")
    op.drop_index("ix_outbox_events_notification_event_id", table_name="outbox_events")
    op.drop_index("ix_outbox_events_status_created", table_name="outbox_events")
    op.drop_table("outbox_events")
    op.drop_index("ix_delivery_attempts_created_at", table_name="delivery_attempts")
    op.drop_index("ix_delivery_attempts_delivery_id", table_name="delivery_attempts")
    op.drop_index("ix_delivery_attempts_event_id", table_name="delivery_attempts")
    op.drop_table("delivery_attempts")
    op.drop_index("ix_notification_deliveries_created_at", table_name="notification_deliveries")
    op.drop_index("ix_notification_deliveries_event_id", table_name="notification_deliveries")
    op.drop_index("ix_notification_deliveries_lease", table_name="notification_deliveries")
    op.drop_index("ix_notification_deliveries_status_retry", table_name="notification_deliveries")
    op.drop_table("notification_deliveries")
    op.drop_index("ix_notification_events_status_created", table_name="notification_events")
    op.drop_index("ix_notification_events_user_created", table_name="notification_events")
    op.drop_table("notification_events")

    bind = op.get_bind()
    sa.Enum(name="outbox_status").drop(bind, checkfirst=True)
    sa.Enum(name="failure_type").drop(bind, checkfirst=True)
    sa.Enum(name="delivery_status").drop(bind, checkfirst=True)
    sa.Enum(name="event_status").drop(bind, checkfirst=True)
