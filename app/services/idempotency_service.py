from __future__ import annotations

import hashlib
import json
from typing import Any


class IdempotencyConflictError(Exception):
    """Raised when an idempotency key is reused with a different request payload."""


def compute_request_hash(
    *,
    event_type: str,
    payload: dict[str, Any],
    channels: list[str],
    recipients: dict[str, str],
) -> str:
    """Compute a deterministic SHA-256 hash of canonical notification request fields."""
    canonical = {
        "event_type": event_type,
        "payload": payload,
        "channels": sorted(channels),
        "recipients": recipients,
    }
    encoded = json.dumps(canonical, sort_keys=True, separators=(",", ":")).encode("utf-8")
    return hashlib.sha256(encoded).hexdigest()
