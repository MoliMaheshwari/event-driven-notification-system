from __future__ import annotations

import json
import re
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.config import settings
from app.models.enums import Channel, DeliveryStatus, EventStatus, FailureType

EMAIL_RE = re.compile(r"^[^@\s]+@[^@\s]+\.[^@\s]+$")


class NotificationCreateRequest(BaseModel):
    """Validated notification ingestion request."""

    event_type: str = Field(..., min_length=1, max_length=128)
    payload: dict[str, Any] = Field(default_factory=dict)
    channels: list[Channel] = Field(..., min_length=1)
    recipients: dict[str, str] = Field(default_factory=dict)
    idempotency_key: str = Field(..., min_length=1, max_length=128)
    target_user_id: str | None = Field(default=None, min_length=1, max_length=128)

    @field_validator("event_type", "idempotency_key")
    @classmethod
    def strip_non_empty(cls, value: str) -> str:
        cleaned = value.strip()
        if not cleaned:
            raise ValueError("Must not be blank")
        return cleaned

    @field_validator("idempotency_key")
    @classmethod
    def check_idempotency_length(cls, value: str) -> str:
        if len(value) > settings.MAX_IDEMPOTENCY_KEY_LENGTH:
            raise ValueError(
                f"idempotency_key exceeds maximum length {settings.MAX_IDEMPOTENCY_KEY_LENGTH}"
            )
        return value

    @field_validator("channels")
    @classmethod
    def validate_channels(cls, channels: list[Channel]) -> list[Channel]:
        deduped = list(dict.fromkeys(channels))
        if len(deduped) > settings.MAX_CHANNELS_PER_REQUEST:
            raise ValueError(
                f"Too many channels; maximum is {settings.MAX_CHANNELS_PER_REQUEST}"
            )
        return deduped

    @field_validator("payload")
    @classmethod
    def validate_payload_size(cls, payload: dict[str, Any]) -> dict[str, Any]:
        encoded = json.dumps(payload, separators=(",", ":")).encode("utf-8")
        if len(encoded) > settings.MAX_PAYLOAD_BYTES:
            raise ValueError(
                f"Payload exceeds maximum size of {settings.MAX_PAYLOAD_BYTES} bytes"
            )
        return payload

    @model_validator(mode="after")
    def validate_channel_specific_fields(self) -> "NotificationCreateRequest":
        normalized_recipients = {
            k.strip().lower(): v.strip()
            for k, v in self.recipients.items()
            if isinstance(k, str) and isinstance(v, str)
        }
        self.recipients = normalized_recipients

        channel_values = {c.value for c in self.channels}
        if Channel.EMAIL.value in channel_values:
            email_addr = normalized_recipients.get(Channel.EMAIL.value, "")
            if not email_addr or not EMAIL_RE.match(email_addr):
                raise ValueError(
                    "recipients.email must be a valid email address when 'email' channel is requested"
                )
            subject = str(self.payload.get("subject") or "").strip()
            message = str(self.payload.get("message") or self.payload.get("body") or "").strip()
            if not subject and not message:
                raise ValueError(
                    "Email notifications require a non-empty payload.subject or payload.message/body"
                )

        if Channel.INAPP.value in channel_values:
            title = str(self.payload.get("title") or self.payload.get("subject") or "").strip()
            message = str(self.payload.get("message") or self.payload.get("body") or "").strip()
            if not title and not message:
                raise ValueError(
                    "In-app notifications require a non-empty payload.title/subject or payload.message/body"
                )

        if Channel.PUSH.value in channel_values and settings.PUSH_PROVIDER_ENABLED:
            token = normalized_recipients.get(Channel.PUSH.value, "")
            if not token:
                raise ValueError(
                    "recipients.push device token is required when push channel is enabled"
                )

        return self


class DeliveryStatusResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    channel: str
    recipient: str | None = None
    status: DeliveryStatus
    attempt_count: int
    next_retry_at: datetime | None = None
    provider_name: str | None = None
    provider_message_id: str | None = None
    last_error_type: FailureType | None = None
    last_error_reason: str | None = None
    delivered_at: datetime | None = None
    created_at: datetime
    updated_at: datetime


class NotificationAcceptedResponse(BaseModel):
    event_id: int
    status: EventStatus
    idempotent_replay: bool = False
    channels: list[str]
    correlation_id: str | None = None


class NotificationDetailResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    user_id: str
    event_type: str
    channels: list[str]
    status: EventStatus
    idempotency_key: str
    correlation_id: str | None = None
    created_at: datetime
    updated_at: datetime
    deliveries: list[DeliveryStatusResponse] = Field(default_factory=list)


class NotificationListResponse(BaseModel):
    items: list[NotificationDetailResponse]
    total: int
    limit: int
    offset: int


class DeliveryAttemptResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: int
    event_id: int
    delivery_id: int
    channel: str
    provider: str | None = None
    attempt_number: int
    status: str
    success: bool
    failure_type: FailureType | None = None
    failure_reason: str | None = None
    provider_message_id: str | None = None
    latency_ms: int | None = None
    created_at: datetime


class ManualRetryRequest(BaseModel):
    reason: str | None = Field(default=None, max_length=512)
    channels: list[Channel] | None = None


class ManualRetryResponse(BaseModel):
    event_id: int
    status: EventStatus
    retried_channels: list[str]
