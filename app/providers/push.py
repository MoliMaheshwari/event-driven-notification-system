from __future__ import annotations

import time
import uuid
from typing import Any

from app.config import settings
from app.providers.base import (
    NotificationProvider,
    PermanentProviderError,
    ProviderRequest,
    ProviderResult,
    UnsupportedChannelError,
)


class PushProvider(NotificationProvider):
    """Push channel provider.

    Marked explicitly unsupported unless PUSH_PROVIDER_ENABLED=true (mock mode for local testing).
    """

    provider_name = "push_mock"

    def send(self, request: ProviderRequest, db: Any = None) -> ProviderResult:
        if not settings.PUSH_PROVIDER_ENABLED:
            raise UnsupportedChannelError(
                "Push channel is unsupported in this deployment (no live push provider configured)",
                provider_name="push_unsupported",
            )

        start = time.monotonic()
        device_token = (request.recipient or "").strip()
        if not device_token:
            raise PermanentProviderError(
                "Push device token recipient is required",
                provider_name=self.provider_name,
            )

        latency_ms = int((time.monotonic() - start) * 1000)
        return ProviderResult(
            provider_name=self.provider_name,
            provider_message_id=f"mock-push-{request.delivery_id}-{uuid.uuid4().hex[:10]}",
            latency_ms=latency_ms,
            metadata={"device_token_prefix": device_token[:8]},
        )
