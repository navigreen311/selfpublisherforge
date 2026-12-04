"""Schemas for the settings API-keys routes (P-01).

Same field names as the originals in ``settings/schemas.py`` (the frontend's
contract), plus the optional expiry the single key implementation supports.
"""

from datetime import datetime
from uuid import UUID

from pydantic import BaseModel, Field


class ApiKeyCreateRequest(BaseModel):
    """API key creation request. ``permissions`` are the key's scopes: read, write, admin."""

    name: str = Field(..., min_length=1, max_length=255)
    permissions: list[str] = Field(default_factory=lambda: ["read"])
    expires_in_days: int | None = Field(None, ge=1, le=365)


class ApiKeyResponse(BaseModel):
    """API key metadata (never the key itself)."""

    id: UUID
    name: str
    key_prefix: str
    permissions: list[str]
    last_used_at: datetime | None = None
    expires_at: datetime | None = None
    created_at: datetime


class ApiKeyCreatedResponse(BaseModel):
    """Returned once, at creation or regeneration: includes the full key."""

    id: UUID
    name: str
    key: str
    key_prefix: str
    permissions: list[str]
    expires_at: datetime | None = None
