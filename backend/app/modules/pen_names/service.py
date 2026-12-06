"""Pen names (P-09, roadmap P-20): author identities, assignment, analytics.

Every query names ``org_id`` explicitly as well as relying on the tenant
guard, and another org's pen name is a 404 exactly like a missing one.

Deleting a pen name that live projects use is never left to the
``ON DELETE SET NULL`` cascade on ``projects.pen_name_id`` (and a soft
delete would not trigger it anyway). The caller must choose:

* nothing  -> 409 ``PEN_NAME_IN_USE``, ``details`` lists every project using it;
* ``reassign_to=<id>`` -> those projects move to that (live, same-org) pen name;
* ``unassign=true``    -> those projects are left with no pen name.

The delete itself is soft (``deleted_at``), audited as ``pen_name.deleted``,
and each moved project emits ``project.updated``.
"""

from __future__ import annotations

import logging
from collections.abc import Iterable
from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import noload

from app.core.audit import record_audit
from app.core.events import emit_event
from app.core.exceptions import AppException
from app.models.project import Book, PenName, Project
from app.modules.pen_names.models import PenNameProfile
from app.modules.pen_names.schemas import (
    PenNameAnalytics,
    PenNameAnalyticsList,
    PenNameCreate,
    PenNameDeleteResponse,
    PenNameListResponse,
    PenNameResponse,
    PenNameUpdate,
    RevenueByCurrency,
)

logger = logging.getLogger(__name__)

REVENUE_BASIS = (
    "Sum of royalty_records.net_revenue, all periods, for royalty records linked "
    "(by book_id) to live books in live projects assigned to the pen name; "
    "grouped by currency, never converted. Records imported without a book_id "
    "cannot be attributed and are not counted."
)


def _not_found() -> AppException:
    return AppException(status_code=404, code="PEN_NAME_NOT_FOUND", message="Pen name not found")


async def require_pen_name(db: AsyncSession, org_id: UUID, pen_name_id: UUID) -> PenName:
    """The live pen name with this id in this org, or 404."""
    pen = (
        await db.execute(
            select(PenName)
            .options(noload(PenName.projects))
            .where(PenName.id == pen_name_id, PenName.org_id == org_id, PenName.deleted_at.is_(None))
        )
    ).scalar_one_or_none()
    if pen is None:
        raise _not_found()
    return pen


async def _profiles(db: AsyncSession, org_id: UUID, ids: Iterable[UUID]) -> dict[UUID, PenNameProfile]:
    id_list = list(ids)
    if not id_list:
        return {}
    rows = (
        (
            await db.execute(
                select(PenNameProfile).where(
                    PenNameProfile.org_id == org_id,
                    PenNameProfile.pen_name_id.in_(id_list),
                    PenNameProfile.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    return {p.pen_name_id: p for p in rows}


async def _get_or_create_profile(db: AsyncSession, org_id: UUID, pen_name_id: UUID) -> PenNameProfile:
    profile = (await _profiles(db, org_id, [pen_name_id])).get(pen_name_id)
    if profile is None:
        profile = PenNameProfile(org_id=org_id, pen_name_id=pen_name_id, is_default=False)
        db.add(profile)
        await db.flush()
    return profile


async def _project_counts(db: AsyncSession, org_id: UUID, ids: Iterable[UUID]) -> dict[UUID, int]:
    id_list = list(ids)
    if not id_list:
        return {}
    rows = await db.execute(
        select(Project.pen_name_id, func.count(Project.id))
        .where(Project.org_id == org_id, Project.deleted_at.is_(None), Project.pen_name_id.in_(id_list))
        .group_by(Project.pen_name_id)
    )
    return {pid: int(n) for pid, n in rows.all()}


async def default_pen_name_id(db: AsyncSession, org_id: UUID) -> UUID | None:
    """The org's default pen name, if it has one that is still live."""
    return (
        await db.execute(
            select(PenNameProfile.pen_name_id)
            .join(PenName, PenName.id == PenNameProfile.pen_name_id)
            .where(
                PenNameProfile.org_id == org_id,
                PenNameProfile.is_default.is_(True),
                PenNameProfile.deleted_at.is_(None),
                PenName.deleted_at.is_(None),
            )
            .limit(1)
        )
    ).scalar_one_or_none()


async def _clear_default(db: AsyncSession, org_id: UUID, except_id: UUID | None = None) -> None:
    rows = (
        (
            await db.execute(
                select(PenNameProfile).where(
                    PenNameProfile.org_id == org_id,
                    PenNameProfile.is_default.is_(True),
                    PenNameProfile.deleted_at.is_(None),
                )
            )
        )
        .scalars()
        .all()
    )
    for row in rows:
        if row.pen_name_id != except_id:
            row.is_default = False
    await db.flush()


async def set_default(db: AsyncSession, org_id: UUID, pen_name_id: UUID | None) -> UUID | None:
    """Make ``pen_name_id`` the org's default (``None`` clears the default)."""
    if pen_name_id is None:
        await _clear_default(db, org_id)
        await db.commit()
        return None
    await require_pen_name(db, org_id, pen_name_id)
    await _clear_default(db, org_id, except_id=pen_name_id)
    profile = await _get_or_create_profile(db, org_id, pen_name_id)
    profile.is_default = True
    await db.commit()
    return pen_name_id


def _to_response(pen: PenName, profile: PenNameProfile | None, project_count: int) -> PenNameResponse:
    return PenNameResponse(
        id=pen.id,
        name=pen.name,
        bio=pen.bio,
        photo_url=profile.photo_url if profile else None,
        website=profile.website if profile else None,
        is_default=bool(profile and profile.is_default),
        active=bool(pen.active) if pen.active is not None else True,
        project_count=project_count,
        created_at=pen.created_at,
        updated_at=pen.updated_at,
    )


async def _response_for(db: AsyncSession, org_id: UUID, pen: PenName) -> PenNameResponse:
    profile = (await _profiles(db, org_id, [pen.id])).get(pen.id)
    counts = await _project_counts(db, org_id, [pen.id])
    return _to_response(pen, profile, counts.get(pen.id, 0))


async def list_pen_names(db: AsyncSession, org_id: UUID) -> PenNameListResponse:
    pens = (
        (
            await db.execute(
                select(PenName)
                .options(noload(PenName.projects))
                .where(PenName.org_id == org_id, PenName.deleted_at.is_(None))
                .order_by(PenName.name.asc(), PenName.created_at.asc())
            )
        )
        .scalars()
        .all()
    )
    ids = [p.id for p in pens]
    profiles = await _profiles(db, org_id, ids)
    counts = await _project_counts(db, org_id, ids)
    items = [_to_response(p, profiles.get(p.id), counts.get(p.id, 0)) for p in pens]
    default_id = next((i.id for i in items if i.is_default), None)
    return PenNameListResponse(pen_names=items, total=len(items), default_pen_name_id=default_id)


async def get_pen_name(db: AsyncSession, org_id: UUID, pen_name_id: UUID) -> PenNameResponse:
    pen = await require_pen_name(db, org_id, pen_name_id)
    return await _response_for(db, org_id, pen)


async def create_pen_name(db: AsyncSession, org_id: UUID, data: PenNameCreate) -> PenNameResponse:
    pen = PenName(org_id=org_id, name=data.name, bio=data.bio, active=True)
    db.add(pen)
    await db.flush()
    if data.is_default:
        await _clear_default(db, org_id)
    db.add(
        PenNameProfile(
            org_id=org_id,
            pen_name_id=pen.id,
            photo_url=data.photo_url,
            website=data.website,
            is_default=data.is_default,
        )
    )
    await db.commit()
    await db.refresh(pen)
    logger.info("Created pen name %s for org %s", pen.id, org_id)
    return await _response_for(db, org_id, pen)


async def update_pen_name(db: AsyncSession, org_id: UUID, pen_name_id: UUID, data: PenNameUpdate) -> PenNameResponse:
    pen = await require_pen_name(db, org_id, pen_name_id)
    fields = data.model_fields_set
    if "name" in fields and data.name is not None:
        pen.name = data.name
    if "bio" in fields:
        pen.bio = data.bio
    if "active" in fields and data.active is not None:
        pen.active = data.active
    if fields & {"photo_url", "website", "is_default"}:
        profile = await _get_or_create_profile(db, org_id, pen.id)
        if "photo_url" in fields:
            profile.photo_url = data.photo_url
        if "website" in fields:
            profile.website = data.website
        if "is_default" in fields and data.is_default is not None:
            if data.is_default:
                await _clear_default(db, org_id, except_id=pen.id)
            profile.is_default = data.is_default
    pen.updated_at = datetime.now(UTC)
    await db.commit()
    await db.refresh(pen)
    return await _response_for(db, org_id, pen)


async def delete_pen_name(
    db: AsyncSession,
    org_id: UUID,
    pen_name_id: UUID,
    *,
    actor_user_id: UUID | str | None,
    reassign_to: UUID | None = None,
    unassign: bool = False,
) -> PenNameDeleteResponse:
    """Soft-delete a pen name; see the module docstring for the in-use rule."""
    if reassign_to is not None and unassign:
        raise AppException(
            status_code=422,
            code="PEN_NAME_DELETE_AMBIGUOUS",
            message="Give either reassign_to or unassign=true, not both",
        )
    pen = await require_pen_name(db, org_id, pen_name_id)
    if reassign_to is not None:
        if reassign_to == pen_name_id:
            raise AppException(
                status_code=422,
                code="PEN_NAME_REASSIGN_TO_SELF",
                message="Cannot reassign projects to the pen name being deleted",
            )
        # 404 when the target is missing or in another org.
        await require_pen_name(db, org_id, reassign_to)

    projects = (
        (
            await db.execute(
                select(Project)
                .where(Project.org_id == org_id, Project.pen_name_id == pen.id, Project.deleted_at.is_(None))
                .order_by(Project.title.asc())
            )
        )
        .scalars()
        .all()
    )
    if projects and reassign_to is None and not unassign:
        raise AppException(
            status_code=409,
            code="PEN_NAME_IN_USE",
            message=(
                f"Pen name is assigned to {len(projects)} project(s). "
                "Pass reassign_to=<pen name id> to move them, or unassign=true to clear them."
            ),
            details=[{"project_id": str(p.id), "title": p.title} for p in projects],
        )

    moved: list[UUID] = []
    now = datetime.now(UTC)
    for project in projects:
        project.pen_name_id = reassign_to
        project.updated_at = now
        moved.append(project.id)
        await emit_event(
            db,
            org_id,
            "project.updated",
            {
                "project_id": str(project.id),
                "changes": ["pen_name_id"],
                "pen_name_id": str(reassign_to) if reassign_to else None,
                "reason": "pen_name.deleted",
            },
        )

    profile = (await _profiles(db, org_id, [pen.id])).get(pen.id)
    if profile is not None:
        profile.is_default = False
        profile.deleted_at = now
    pen.deleted_at = now
    pen.active = False

    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="pen_name.deleted",
        target_type="pen_name",
        target_id=pen.id,
        metadata={
            "projects": [str(i) for i in moved],
            "reassigned_to": str(reassign_to) if reassign_to else None,
            "unassigned": bool(unassign and moved),
        },
    )
    await db.commit()
    return PenNameDeleteResponse(
        id=pen.id,
        reassigned_project_ids=moved if reassign_to else [],
        reassigned_to=reassign_to,
        unassigned_project_ids=moved if reassign_to is None else [],
    )


async def analytics(db: AsyncSession, org_id: UUID, pen_name_id: UUID | None = None) -> PenNameAnalyticsList:
    """Per-pen-name project/book counts and attributable royalty revenue."""
    from app.modules.analytics.models import RoyaltyRecord

    pen_query = (
        select(PenName)
        .options(noload(PenName.projects))
        .where(PenName.org_id == org_id, PenName.deleted_at.is_(None))
        .order_by(PenName.name.asc())
    )
    if pen_name_id is not None:
        await require_pen_name(db, org_id, pen_name_id)
        pen_query = pen_query.where(PenName.id == pen_name_id)
    pens = (await db.execute(pen_query)).scalars().all()
    ids = [p.id for p in pens]
    project_counts = await _project_counts(db, org_id, ids)

    book_counts: dict[UUID, int] = {}
    revenue: dict[UUID, list[RevenueByCurrency]] = {}
    if ids:
        live_books = (
            select(Book.id.label("book_id"), Project.pen_name_id.label("pen_name_id"))
            .join(Project, Project.id == Book.project_id)
            .where(
                Project.org_id == org_id,
                Project.deleted_at.is_(None),
                Project.pen_name_id.in_(ids),
                Book.deleted_at.is_(None),
            )
            .subquery()
        )
        rows = await db.execute(
            select(live_books.c.pen_name_id, func.count(live_books.c.book_id)).group_by(live_books.c.pen_name_id)
        )
        book_counts = {pid: int(n) for pid, n in rows.all()}

        rev_rows = await db.execute(
            select(
                live_books.c.pen_name_id,
                RoyaltyRecord.currency,
                func.coalesce(func.sum(RoyaltyRecord.net_revenue), 0),
                func.count(RoyaltyRecord.id),
            )
            .join(live_books, live_books.c.book_id == RoyaltyRecord.book_id)
            .where(RoyaltyRecord.org_id == org_id, RoyaltyRecord.deleted_at.is_(None))
            .group_by(live_books.c.pen_name_id, RoyaltyRecord.currency)
            .order_by(RoyaltyRecord.currency)
        )
        for pid, currency, total, count in rev_rows.all():
            amount = Decimal(str(total)).quantize(Decimal("0.01"))
            revenue.setdefault(pid, []).append(
                RevenueByCurrency(currency=currency, net_revenue=str(amount), record_count=int(count))
            )

    items = [
        PenNameAnalytics(
            pen_name_id=p.id,
            name=p.name,
            project_count=project_counts.get(p.id, 0),
            book_count=book_counts.get(p.id, 0),
            revenue=revenue.get(p.id, []),
            revenue_basis=REVENUE_BASIS,
        )
        for p in pens
    ]
    return PenNameAnalyticsList(items=items, revenue_basis=REVENUE_BASIS)
