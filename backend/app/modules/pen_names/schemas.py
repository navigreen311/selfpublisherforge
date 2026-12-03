"""Request/response schemas for pen names (P-09, roadmap P-20)."""

from __future__ import annotations

from datetime import datetime
from urllib.parse import urlsplit
from uuid import UUID

from pydantic import BaseModel, Field, field_validator

_MAX_URL = 2048


def _http_url(value: str | None) -> str | None:
    """Accept only absolute http(s) URLs.

    The photo URL and website are rendered as ``<img src>`` / ``<a href>`` on
    the pen-names page, so a ``javascript:`` or ``data:`` URL would be stored
    script. The server never fetches either URL, so no SSRF check is needed.
    An empty string clears the field.
    """
    if value is None:
        return None
    value = value.strip()
    if not value:
        return None
    parts = urlsplit(value)
    if parts.scheme not in ("http", "https") or not parts.netloc:
        raise ValueError("must be an absolute http(s) URL")
    return value


class PenNameCreate(BaseModel):
    name: str = Field(..., min_length=1, max_length=255)
    bio: str | None = Field(None, max_length=10_000)
    photo_url: str | None = Field(None, max_length=_MAX_URL)
    website: str | None = Field(None, max_length=_MAX_URL)
    is_default: bool = False

    @field_validator("photo_url", "website")
    @classmethod
    def _check_urls(cls, v: str | None) -> str | None:
        return _http_url(v)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str) -> str:
        v = v.strip()
        if not v:
            raise ValueError("name must not be blank")
        return v


class PenNameUpdate(BaseModel):
    """Partial update. ``is_default=true`` makes this the org's default;
    ``is_default=false`` on the current default leaves the org with none."""

    name: str | None = Field(None, min_length=1, max_length=255)
    bio: str | None = Field(None, max_length=10_000)
    photo_url: str | None = Field(None, max_length=_MAX_URL)
    website: str | None = Field(None, max_length=_MAX_URL)
    is_default: bool | None = None
    active: bool | None = None

    @field_validator("photo_url", "website")
    @classmethod
    def _check_urls(cls, v: str | None) -> str | None:
        return _http_url(v)

    @field_validator("name")
    @classmethod
    def _strip_name(cls, v: str | None) -> str | None:
        if v is None:
            return None
        v = v.strip()
        if not v:
            raise ValueError("name must not be blank")
        return v


class PenNameResponse(BaseModel):
    id: UUID
    name: str
    bio: str | None = None
    photo_url: str | None = None
    website: str | None = None
    is_default: bool = False
    active: bool = True
    project_count: int = 0
    created_at: datetime
    updated_at: datetime


class PenNameListResponse(BaseModel):
    pen_names: list[PenNameResponse]
    total: int
    default_pen_name_id: UUID | None = None


class RevenueByCurrency(BaseModel):
    currency: str
    net_revenue: str  # decimal as a string, never a float
    record_count: int


class PenNameAnalytics(BaseModel):
    pen_name_id: UUID
    name: str
    project_count: int
    book_count: int
    revenue: list[RevenueByCurrency]
    revenue_basis: str


class PenNameAnalyticsList(BaseModel):
    items: list[PenNameAnalytics]
    revenue_basis: str


class DefaultPenNameResponse(BaseModel):
    default_pen_name_id: UUID | None


class DefaultPenNameRequest(BaseModel):
    pen_name_id: UUID | None = None


class ProjectPenNameRequest(BaseModel):
    """Assign (or with ``null``, unassign) a pen name on a project."""

    pen_name_id: UUID | None = None


class PenNameDeleteResponse(BaseModel):
    id: UUID
    deleted: bool = True
    reassigned_project_ids: list[UUID] = []
    reassigned_to: UUID | None = None
    unassigned_project_ids: list[UUID] = []
