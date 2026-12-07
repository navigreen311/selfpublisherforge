"""SQLAlchemy models for the pen_names module (P-09, roadmap P-20).

The ``pen_names`` table itself predates the platform sprint: it lives in
``app/models/project.py`` (``PenName``: name, bio, brand_guidelines, active),
and ``projects.pen_name_id`` already points at it. That file is shared with
other packages, so the fields P-20 adds -- a photo URL, a website and the
org's default flag -- live in a one-to-one side table here instead of new
columns on ``pen_names``.

``pen_name_profiles`` has exactly one row per pen name (``pen_name_id`` is
unique). At most one live profile per org has ``is_default`` set: a partial
unique index enforces it on PostgreSQL, and the service clears the previous
default before setting a new one, so the rule holds on SQLite too.
"""

from __future__ import annotations

import uuid

from sqlalchemy import Boolean, ForeignKey, Index, Text, text
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel


class PenNameProfile(TenantModel):
    """Photo, website and default flag for one pen name."""

    __tablename__ = "pen_name_profiles"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    pen_name_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("pen_names.id", ondelete="CASCADE"), nullable=False, unique=True
    )
    photo_url: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    website: Mapped[str | None] = mapped_column(Text, nullable=True, default=None)
    is_default: Mapped[bool] = mapped_column(Boolean, nullable=False, default=False, server_default="false")

    __table_args__ = (
        Index(
            "uq_pen_name_profiles_one_default_per_org",
            "org_id",
            unique=True,
            postgresql_where=text("is_default AND deleted_at IS NULL"),
        ),
    )
