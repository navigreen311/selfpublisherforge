"""Request/response schemas for bulk project operations (P-09, roadmap P-26)."""

from __future__ import annotations

from typing import Literal
from uuid import UUID

from pydantic import BaseModel, Field, field_validator, model_validator

MAX_BULK_ITEMS = 200
MAX_TAGS_PER_REQUEST = 20


class BulkProjectIds(BaseModel):
    project_ids: list[UUID] = Field(..., min_length=1, max_length=MAX_BULK_ITEMS)


class BulkStatusRequest(BulkProjectIds):
    status: str = Field(..., pattern="^(draft|active|completed|archived)$")


class BulkTagRequest(BulkProjectIds):
    add: list[str] = Field(default_factory=list, max_length=MAX_TAGS_PER_REQUEST)
    remove: list[str] = Field(default_factory=list, max_length=MAX_TAGS_PER_REQUEST)

    @field_validator("add", "remove")
    @classmethod
    def _normalise(cls, tags: list[str]) -> list[str]:
        from app.modules.projects.service import normalize_tag

        out: list[str] = []
        for raw in tags:
            if len(raw) > 200:
                raise ValueError("tag too long")
            tag = normalize_tag(raw)
            if not tag:
                raise ValueError("tags must not be blank")
            if tag not in out:
                out.append(tag)
        return out

    @model_validator(mode="after")
    def _something_to_do(self) -> BulkTagRequest:
        if not self.add and not self.remove:
            raise ValueError("give at least one tag to add or remove")
        if set(self.add) & set(self.remove):
            raise ValueError("a tag cannot be both added and removed")
        return self


class BulkDeleteRequest(BulkProjectIds):
    pass


class BulkExportRequest(BulkProjectIds):
    format: Literal["csv", "json"] = "csv"


class BulkItemResult(BaseModel):
    project_id: UUID
    ok: bool
    # Failure codes: not_found (missing, deleted, or another org's -- not
    # distinguished, so ids in other orgs are not confirmed), forbidden.
    # Success codes: updated, unchanged, deleted.
    code: str
    message: str | None = None


class BulkResult(BaseModel):
    action: str
    requested: int
    succeeded: int
    failed: int
    results: list[BulkItemResult]
