"""Request/response schemas for the privacy routes."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any

from pydantic import BaseModel, ConfigDict, Field


class PrivacyRequestOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    kind: str
    status: str
    created_at: datetime | None = None
    scheduled_for: datetime | None = None
    completed_at: datetime | None = None
    cancelled_at: datetime | None = None
    expires_at: datetime | None = None
    file_size: int | None = None
    error: str | None = None


class PrivacyRequestList(BaseModel):
    items: list[PrivacyRequestOut]
    export_ttl_hours: int
    erasure_grace_days: int


class ErasureRequestIn(BaseModel):
    password: str = Field(min_length=1, max_length=1024)
    confirm: bool = Field(description="Must be true: the user confirms they want the account erased.")


class InventoryOut(BaseModel):
    sections: list[dict[str, Any]]
