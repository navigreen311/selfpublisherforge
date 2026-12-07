"""Per-organization integration connections (P-22, T-052).

One row per (org, provider) for the third-party services an organization
connects with its own credentials (Amazon PA-API, IngramSpark, Draft2Digital).
The credentials are stored only as a Fernet token in ``credentials_encrypted``
(see ``crypto.py``) and are never returned by any route; ``hint`` holds the
last four characters of the primary key so the UI can tell two keys apart.

Registered through ``app/modules/preferences/models.py``, which the frozen
model barrel imports.
"""

from __future__ import annotations

import uuid
from datetime import datetime

from sqlalchemy import Boolean, DateTime, ForeignKey, String, Text, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel


class IntegrationConnection(TenantModel):
    __tablename__ = "integration_connections"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    provider: Mapped[str] = mapped_column(String(50), nullable=False)
    credentials_encrypted: Mapped[str] = mapped_column(Text, nullable=False)
    hint: Mapped[str | None] = mapped_column(String(16), nullable=True, default=None)
    connected_by: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("users.id", ondelete="SET NULL"), nullable=True, default=None
    )
    last_tested_at: Mapped[datetime | None] = mapped_column(DateTime(timezone=True), nullable=True, default=None)
    last_test_ok: Mapped[bool | None] = mapped_column(Boolean, nullable=True, default=None)
    last_test_message: Mapped[str | None] = mapped_column(String(255), nullable=True, default=None)

    __table_args__ = (UniqueConstraint("org_id", "provider", name="uq_integration_connections_org_provider"),)
