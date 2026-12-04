"""Bulk project operations (P-09, roadmap P-26).

The rule this module exists to keep: authorisation is decided for EVERY
item, never once for the batch. A bulk endpoint that checks the first row
and then applies the change to the rest is how a tenancy boundary gets
crossed in a single request. So each id is looked up on its own, with the
caller's ``org_id`` in the WHERE clause (on top of the tenant guard), and
passed through ``authorize_item`` before anything is changed.

An id that is missing, already deleted, or in another org fails with
``not_found`` -- the three are not distinguished, so a batch cannot be used
to probe which ids exist elsewhere. Items that fail are reported and skipped;
the others are applied. Lookups and checks happen before any write, so a
per-item failure never leaves a half-applied item; an unexpected database
error aborts the whole request and nothing is committed.
"""

from __future__ import annotations

import csv
import io
import json
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.events import emit_event
from app.models.project import PenName, Project, ProjectStatus
from app.modules.bulk_ops.models import ProjectTag
from app.modules.bulk_ops.schemas import BulkItemResult, BulkResult
from app.modules.projects import service as projects

WRITE_ROLES = ("owner", "admin", "editor", "writer")
READ_ROLES = ("owner", "admin", "editor", "writer", "viewer")

# Which roles may do what to a single project. Mirrors the single-project
# endpoints: anyone in the org may read, writing roles may change or delete.
ACTION_ROLES: dict[str, tuple[str, ...]] = {
    "status": WRITE_ROLES,
    "tag": WRITE_ROLES,
    "delete": WRITE_ROLES,
    "export": READ_ROLES,
}


@dataclass
class _Item:
    project_id: UUID
    project: Project | None
    error: BulkItemResult | None


def _dedupe(ids: list[UUID]) -> list[UUID]:
    seen: set[UUID] = set()
    out: list[UUID] = []
    for i in ids:
        if i not in seen:
            seen.add(i)
            out.append(i)
    return out


def authorize_item(user: Mapping[str, Any], project: Project | None, action: str) -> str | None:
    """The failure code for ``user`` doing ``action`` to ``project``, or None if allowed."""
    if project is None or project.deleted_at is not None:
        return "not_found"
    if str(project.org_id) != str(user["org_id"]):
        return "not_found"
    if user.get("role") not in ACTION_ROLES[action]:
        return "forbidden"
    return None


async def _resolve(db: AsyncSession, user: Mapping[str, Any], ids: list[UUID], action: str) -> list[_Item]:
    org_id = user["org_id"]
    items: list[_Item] = []
    for project_id in _dedupe(ids):
        project = (
            await db.execute(
                select(Project).where(
                    Project.id == project_id,
                    Project.org_id == org_id,
                    Project.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        code = authorize_item(user, project, action)
        if code is not None:
            message = "Project not found" if code == "not_found" else "Not permitted for your role"
            items.append(
                _Item(project_id, None, BulkItemResult(project_id=project_id, ok=False, code=code, message=message))
            )
        else:
            items.append(_Item(project_id, project, None))
    return items


def _result(action: str, results: list[BulkItemResult]) -> BulkResult:
    ok = sum(1 for r in results if r.ok)
    return BulkResult(action=action, requested=len(results), succeeded=ok, failed=len(results) - ok, results=results)


async def bulk_set_status(db: AsyncSession, user: Mapping[str, Any], ids: list[UUID], status: str) -> BulkResult:
    new_status = ProjectStatus(status)
    results: list[BulkItemResult] = []
    now = datetime.now(UTC)
    for item in await _resolve(db, user, ids, "status"):
        if item.error is not None:
            results.append(item.error)
            continue
        project = item.project
        if project is None:  # _resolve pairs every error-free item with its project
            continue
        if projects._enum_value(project.status) == new_status.value:
            results.append(BulkItemResult(project_id=project.id, ok=True, code="unchanged"))
            continue
        old = projects._enum_value(project.status)
        project.status = new_status
        project.updated_at = now
        await emit_event(
            db,
            project.org_id,
            "project.updated",
            {"project_id": str(project.id), "changes": ["status"], "status": new_status.value, "previous": old},
        )
        results.append(BulkItemResult(project_id=project.id, ok=True, code="updated"))
    await db.commit()
    return _result("status", results)


async def bulk_tag(
    db: AsyncSession, user: Mapping[str, Any], ids: list[UUID], add: list[str], remove: list[str]
) -> BulkResult:
    results: list[BulkItemResult] = []
    for item in await _resolve(db, user, ids, "tag"):
        if item.error is not None:
            results.append(item.error)
            continue
        project = item.project
        if project is None:  # _resolve pairs every error-free item with its project
            continue
        existing = {
            t.tag: t
            for t in (
                await db.execute(
                    select(ProjectTag).where(
                        ProjectTag.org_id == project.org_id,
                        ProjectTag.project_id == project.id,
                    )
                )
            )
            .scalars()
            .all()
        }
        changed = False
        for tag in add:
            row = existing.get(tag)
            if row is None:
                db.add(ProjectTag(org_id=project.org_id, project_id=project.id, tag=tag))
                changed = True
            elif row.deleted_at is not None:
                row.deleted_at = None
                changed = True
        for tag in remove:
            row = existing.get(tag)
            if row is not None and row.deleted_at is None:
                await db.delete(row)
                changed = True
        if changed:
            project.updated_at = datetime.now(UTC)
            await emit_event(
                db,
                project.org_id,
                "project.updated",
                {"project_id": str(project.id), "changes": ["tags"], "added": add, "removed": remove},
            )
        await db.flush()
        results.append(BulkItemResult(project_id=project.id, ok=True, code="updated" if changed else "unchanged"))
    await db.commit()
    return _result("tag", results)


async def bulk_delete(db: AsyncSession, user: Mapping[str, Any], ids: list[UUID]) -> BulkResult:
    """Soft delete; each deleted project gets its own audit row and event."""
    results: list[BulkItemResult] = []
    for item in await _resolve(db, user, ids, "delete"):
        if item.error is not None:
            results.append(item.error)
            continue
        project = item.project
        if project is None:  # _resolve pairs every error-free item with its project
            continue
        await projects.soft_delete(db, project, actor_user_id=user.get("user_id"), reason="user", via="bulk")
        results.append(BulkItemResult(project_id=project.id, ok=True, code="deleted"))
    await db.commit()
    return _result("delete", results)


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------

EXPORT_COLUMNS = (
    "id",
    "title",
    "project_type",
    "status",
    "genre",
    "subgenre",
    "book_type",
    "language",
    "marketplace",
    "target_word_count",
    "target_date",
    "target_launch_date",
    "pen_name",
    "tags",
    "book_count",
    "created_at",
    "updated_at",
)

# A cell that starts with one of these is evaluated as a formula by Excel,
# LibreOffice and Sheets ("CSV injection"). Project titles are user input.
_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: str) -> str:
    return "'" + value if value.startswith(_FORMULA_PREFIXES) else value


def _iso(value: Any) -> str | None:
    return value.isoformat() if value is not None else None


@dataclass
class ExportFile:
    content: bytes
    media_type: str
    filename: str
    exported: list[UUID]
    failed: list[BulkItemResult]


async def bulk_export(db: AsyncSession, user: Mapping[str, Any], ids: list[UUID], fmt: str) -> ExportFile:
    """Build a CSV or JSON file of the selected projects the caller may read."""
    items = await _resolve(db, user, ids, "export")
    failed = [i.error for i in items if i.error is not None]
    chosen = [i.project for i in items if i.project is not None]
    org_id = user["org_id"]

    tags = await projects.tags_for(db, org_id, [p.id for p in chosen])
    pen_ids = {p.pen_name_id for p in chosen if p.pen_name_id}
    pen_names: dict[UUID, str] = {}
    if pen_ids:
        rows = await db.execute(
            select(PenName.id, PenName.name).where(PenName.org_id == org_id, PenName.id.in_(pen_ids))
        )
        pen_names = {pid: name for pid, name in rows.all()}

    records: list[dict[str, Any]] = []
    for p in chosen:
        live_books = [b for b in (p.books or []) if b.deleted_at is None]
        records.append(
            {
                "id": str(p.id),
                "title": p.title,
                "project_type": projects._enum_value(p.type),
                "status": projects._enum_value(p.status),
                "genre": p.genre,
                "subgenre": p.subgenre,
                "book_type": p.book_type,
                "language": p.language,
                "marketplace": p.marketplace,
                "target_word_count": p.target_word_count,
                "target_date": _iso(p.target_date),
                "target_launch_date": _iso(p.target_launch_date),
                "pen_name": pen_names.get(p.pen_name_id) if p.pen_name_id else None,
                "tags": tags.get(p.id, []),
                "book_count": len(live_books),
                "created_at": _iso(p.created_at),
                "updated_at": _iso(p.updated_at),
            }
        )

    stamp = datetime.now(UTC).strftime("%Y%m%d-%H%M%S")
    if fmt == "json":
        payload = {
            "exported_at": datetime.now(UTC).isoformat(),
            "count": len(records),
            "projects": records,
            "failed": [f.model_dump(mode="json") for f in failed],
        }
        content = json.dumps(payload, indent=2, ensure_ascii=False).encode("utf-8")
        media_type, filename = "application/json", f"projects-{stamp}.json"
    else:
        buf = io.StringIO()
        writer = csv.writer(buf, lineterminator="\r\n")
        writer.writerow(EXPORT_COLUMNS)
        for rec in records:
            row = []
            for col in EXPORT_COLUMNS:
                value = rec[col]
                if isinstance(value, list):
                    value = "; ".join(value)
                row.append(_csv_safe("" if value is None else str(value)))
            writer.writerow(row)
        # BOM so Excel opens UTF-8 titles correctly.
        content = ("﻿" + buf.getvalue()).encode("utf-8")
        media_type, filename = "text/csv; charset=utf-8", f"projects-{stamp}.csv"

    await record_audit(
        db,
        actor_user_id=user.get("user_id"),
        org_id=org_id,
        action="project.exported",
        target_type="project",
        metadata={
            "format": fmt,
            "count": len(records),
            "project_ids": [r["id"] for r in records],
            "failed": len(failed),
        },
    )
    await db.commit()
    return ExportFile(
        content=content,
        media_type=media_type,
        filename=filename,
        exported=[p.id for p in chosen],
        failed=failed,
    )
