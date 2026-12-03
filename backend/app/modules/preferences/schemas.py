"""Schemas for per-user preferences, favorites and onboarding state (P-22)."""

from __future__ import annotations

import re
import uuid
from datetime import datetime
from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

Theme = Literal["light", "dark", "system"]
Language = Literal["en", "es", "de"]
DateFormat = Literal["MMM d, yyyy", "MM/dd/yyyy", "dd/MM/yyyy", "yyyy-MM-dd"]
FavoriteType = Literal["book", "project", "page"]
OnboardingStatus = Literal["not_started", "in_progress", "completed", "skipped"]
OnboardingStep = Literal["welcome", "project", "kdp", "ai"]

# An in-app path: "/" followed by lowercase segments. No scheme, no host, no
# "//" (protocol-relative), no query -- a landing page or pinned page can only
# ever navigate inside the app. Linear pattern (no nested quantifiers).
_APP_PATH = re.compile(r"/[a-z0-9\-/]{0,98}")


def _check_app_path(value: str) -> str:
    if not _APP_PATH.fullmatch(value) or "//" in value:
        raise ValueError("must be an in-app path such as /dashboard")
    return value


class PreferencesOut(BaseModel):
    theme: Theme
    language: Language
    default_landing_page: str
    date_format: DateFormat
    updated_at: datetime | None = None


class PreferencesUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    theme: Theme | None = None
    language: Language | None = None
    default_landing_page: str | None = Field(default=None, max_length=100)
    date_format: DateFormat | None = None

    @field_validator("default_landing_page")
    @classmethod
    def _landing(cls, value: str | None) -> str | None:
        return None if value is None else _check_app_path(value)


class FavoriteCreate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    item_type: FavoriteType
    item_id: str = Field(..., min_length=1, max_length=255)
    label: str | None = Field(default=None, max_length=255)


class FavoriteOut(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    item_type: str
    item_id: str
    label: str
    href: str
    created_at: datetime | None = None


class FavoriteLookupOut(BaseModel):
    pinned: bool
    favorite: FavoriteOut | None = None


class OnboardingOut(BaseModel):
    status: OnboardingStatus
    step: OnboardingStep | None = None
    project_id: uuid.UUID | None = None


class OnboardingUpdate(BaseModel):
    model_config = ConfigDict(extra="forbid")

    status: Literal["in_progress", "completed", "skipped"]
    step: OnboardingStep | None = None
    project_id: uuid.UUID | None = None
