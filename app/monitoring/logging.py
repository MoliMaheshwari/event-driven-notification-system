from __future__ import annotations

import contextvars
import json
import logging
import sys
from typing import Any

from app.config import settings
from app.database import utc_now

correlation_id_ctx: contextvars.ContextVar[str | None] = contextvars.ContextVar(
    "correlation_id", default=None
)

SENSITIVE_KEYS = frozenset(
    {
        "password",
        "smtp_password",
        "secret",
        "jwt_secret_key",
        "token",
        "access_token",
        "authorization",
        "api_key",
        "x-api-key",
        "raw_key",
    }
)


def redact_dict(data: Any) -> Any:
    """Recursively redact sensitive keys from dictionaries before logging."""
    if isinstance(data, dict):
        sanitized: dict[str, Any] = {}
        for k, v in data.items():
            if str(k).lower() in SENSITIVE_KEYS:
                sanitized[k] = "[REDACTED]"
            else:
                sanitized[k] = redact_dict(v)
        return sanitized
    if isinstance(data, list):
        return [redact_dict(item) for item in data]
    return data


class StructuredJsonFormatter(logging.Formatter):
    """Formats log records as single-line JSON with correlation and trace fields."""

    EXTRA_FIELDS = (
        "notification_id",
        "delivery_id",
        "attempt_number",
        "channel",
        "provider",
        "duration_ms",
        "outcome",
        "error_category",
        "correlation_id",
        "user_id",
        "outbox_id",
        "method",
        "path",
        "status_code",
    )

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "timestamp": utc_now().isoformat(),
            "level": record.levelname,
            "logger": record.name,
            "message": record.getMessage(),
        }
        cid = getattr(record, "correlation_id", None) or correlation_id_ctx.get()
        if cid:
            payload["correlation_id"] = cid

        for field in self.EXTRA_FIELDS:
            if field == "correlation_id":
                continue
            val = getattr(record, field, None)
            if val is not None:
                payload[field] = val

        extra_context = getattr(record, "context", None)
        if isinstance(extra_context, dict):
            payload["context"] = redact_dict(extra_context)

        if record.exc_info:
            payload["exception"] = self.formatException(record.exc_info)

        return json.dumps(payload, default=str)


def configure_logging(level: str | None = None) -> None:
    """Configure root logger with structured JSON output."""
    log_level = getattr(logging, (level or settings.LOG_LEVEL).upper(), logging.INFO)
    handler = logging.StreamHandler(sys.stdout)
    handler.setFormatter(StructuredJsonFormatter())

    root = logging.getLogger()
    root.handlers.clear()
    root.addHandler(handler)
    root.setLevel(log_level)


def get_logger(name: str) -> logging.Logger:
    return logging.getLogger(name)
