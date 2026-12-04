"""Request/response schemas for the webhooks API."""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.modules.webhooks.catalogue import is_valid_pattern

MAX_EVENT_PATTERNS = 50


def _check_patterns(value: list[str]) -> list[str]:
    cleaned: list[str] = []
    for item in value:
        item = item.strip()
        if not is_valid_pattern(item):
            raise ValueError(f"invalid event type {item!r}: use 'book.created', 'book.*' or '*'")
        if item not in cleaned:
            cleaned.append(item)
    if not cleaned:
        raise ValueError("subscribe to at least one event type")
    return cleaned


class EndpointCreate(BaseModel):
    url: str = Field(min_length=1, max_length=2048)
    event_types: list[str] = Field(min_length=1, max_length=MAX_EVENT_PATTERNS)
    description: str | None = Field(default=None, max_length=255)
    is_active: bool = True

    @field_validator("event_types")
    @classmethod
    def _patterns(cls, value: list[str]) -> list[str]:
        return _check_patterns(value)


class EndpointUpdate(BaseModel):
    url: str | None = Field(default=None, min_length=1, max_length=2048)
    event_types: list[str] | None = Field(default=None, min_length=1, max_length=MAX_EVENT_PATTERNS)
    description: str | None = Field(default=None, max_length=255)
    is_active: bool | None = None

    @field_validator("event_types")
    @classmethod
    def _patterns(cls, value: list[str] | None) -> list[str] | None:
        return None if value is None else _check_patterns(value)


class RotateSecretRequest(BaseModel):
    # How long the previous secret keeps signing deliveries alongside the new one.
    overlap_hours: int = Field(default=24, ge=0, le=168)


class EndpointResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    url: str
    description: str | None = None
    event_types: list[str]
    is_active: bool
    status: str  # active | inactive | disabled
    consecutive_failures: int
    disabled_at: datetime | None = None
    disabled_reason: str | None = None
    last_delivery_at: datetime | None = None
    last_response_code: int | None = None
    secret_rotated_at: datetime | None = None
    previous_secret_expires_at: datetime | None = None
    created_at: datetime
    updated_at: datetime | None = None


class EndpointWithSecret(EndpointResponse):
    """Returned once, at creation and at rotation. The secret is never shown again."""

    secret: str


class AttemptResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    attempt_number: int
    success: bool
    status_code: int | None = None
    latency_ms: int | None = None
    response_body: str | None = None
    error: str | None = None
    request_url: str
    created_at: datetime


class DeliveryResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: UUID
    endpoint_id: UUID
    event_id: UUID
    event_type: str
    is_test: bool
    status: str
    attempt_count: int
    max_attempts: int
    next_attempt_at: datetime | None = None
    last_status_code: int | None = None
    last_error: str | None = None
    completed_at: datetime | None = None
    created_at: datetime


class DeliveryDetail(DeliveryResponse):
    payload: dict[str, Any]
    attempts: list[AttemptResponse]


class DeliveryPage(BaseModel):
    items: list[DeliveryResponse]
    total: int
    limit: int
    offset: int


class TestEventResponse(BaseModel):
    delivery_id: UUID
    event_id: UUID
    status: str
    message: str


class EventTypeResponse(BaseModel):
    type: str
    description: str
    emitted_by: str
    payload: dict[str, str]
