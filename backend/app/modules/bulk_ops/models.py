"""SQLAlchemy models for the bulk_ops module (P-09, roadmap P-26).

``project_tags`` holds the free-form labels the projects list can bulk-apply
and filter by. ``projects.keywords`` is not reused: those are the up-to-seven
marketplace (KDP) search keywords that get published with the book, not
private organising labels.

Tags are stored normalised (trimmed, lower-cased, at most 50 characters), one
row per (project, tag).
"""

from __future__ import annotations

import uuid

from sqlalchemy import ForeignKey, Index, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel


class ProjectTag(TenantModel):
    """One organising label on one project."""

    __tablename__ = "project_tags"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    project_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("projects.id", ondelete="CASCADE"), nullable=False, index=True
    )
    tag: Mapped[str] = mapped_column(String(50), nullable=False)

    __table_args__ = (
        UniqueConstraint("project_id", "tag", name="uq_project_tags_project_tag"),
        Index("ix_project_tags_org_tag", "org_id", "tag"),
    )
