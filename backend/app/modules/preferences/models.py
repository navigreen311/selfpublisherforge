"""SQLAlchemy models for the preferences module (P-22).

This file is imported by ``app/models/__init__.py`` (the barrel P-00 froze), so
every table P-22 owns is registered from here -- including
``IntegrationConnection``, which lives with its routes in
``app/modules/settings/integrations/models.py`` and is re-exported below so the
metadata (``create_all`` in tests, the tenant-table map) always sees it.

* ``UserPreference`` -- one row per user: theme, language, landing page, date
  format, and the project the onboarding wizard created. Onboarding *progress*
  itself lives on ``User.onboarding_state`` (written through the ORM by
  ``preferences.service``; ``users/**`` is not edited).
* ``Favorite`` -- a pinned book, project or page, private to the user who
  pinned it.
"""

from __future__ import annotations

import uuid

from sqlalchemy import CheckConstraint, ForeignKey, String, UniqueConstraint
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel
from app.modules.settings.integrations.models import IntegrationConnection

THEMES = ("light", "dark", "system")
LANGUAGES = ("en", "es", "de")
DATE_FORMATS = ("MMM d, yyyy", "MM/dd/yyyy", "dd/MM/yyyy", "yyyy-MM-dd")
FAVORITE_TYPES = ("book", "project", "page")

DEFAULT_THEME = "system"
DEFAULT_LANGUAGE = "en"
DEFAULT_LANDING_PAGE = "/dashboard"
DEFAULT_DATE_FORMAT = "MMM d, yyyy"


class UserPreference(TenantModel):
    __tablename__ = "user_preferences"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, unique=True, index=True
    )
    theme: Mapped[str] = mapped_column(String(10), nullable=False, default=DEFAULT_THEME, server_default="system")
    language: Mapped[str] = mapped_column(String(10), nullable=False, default=DEFAULT_LANGUAGE, server_default="en")
    default_landing_page: Mapped[str] = mapped_column(
        String(100), nullable=False, default=DEFAULT_LANDING_PAGE, server_default="/dashboard"
    )
    date_format: Mapped[str] = mapped_column(
        String(20), nullable=False, default=DEFAULT_DATE_FORMAT, server_default="MMM d, yyyy"
    )
    onboarding_project_id: Mapped[uuid.UUID | None] = mapped_column(
        ForeignKey("projects.id", ondelete="SET NULL"), nullable=True, default=None
    )


class Favorite(TenantModel):
    __tablename__ = "favorites"

    org_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False, index=True
    )
    user_id: Mapped[uuid.UUID] = mapped_column(
        ForeignKey("users.id", ondelete="CASCADE"), nullable=False, index=True
    )
    item_type: Mapped[str] = mapped_column(String(20), nullable=False)
    # A UUID for books/projects, an app path (``/royalties``) for pages.
    item_id: Mapped[str] = mapped_column(String(255), nullable=False)
    label: Mapped[str] = mapped_column(String(255), nullable=False)

    __table_args__ = (
        UniqueConstraint("user_id", "item_type", "item_id", name="uq_favorites_user_item"),
        CheckConstraint("item_type IN ('book', 'project', 'page')", name="ck_favorites_item_type"),
    )


__all__ = [
    "DATE_FORMATS",
    "FAVORITE_TYPES",
    "LANGUAGES",
    "THEMES",
    "Favorite",
    "IntegrationConnection",
    "UserPreference",
]
