"""Per-user preferences, favorites and onboarding state (P-22, T-052/T-053).

Everything here is keyed by the *calling user* as well as the org: the tenant
guard keeps org B out of org A's rows, and the explicit ``user_id`` filter keeps
a colleague in the same org out of your favorites and preferences.
"""

from __future__ import annotations

import uuid
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Book, Project
from app.models.user import User
from app.modules.preferences.models import (
    DEFAULT_DATE_FORMAT,
    DEFAULT_LANDING_PAGE,
    DEFAULT_LANGUAGE,
    DEFAULT_THEME,
    Favorite,
    UserPreference,
)
from app.modules.preferences.schemas import _check_app_path

MAX_FAVORITES_PER_USER = 200

# ---------------------------------------------------------------------------
# Preferences
# ---------------------------------------------------------------------------


async def _get_row(db: AsyncSession, user_id: uuid.UUID) -> UserPreference | None:
    return (await db.execute(select(UserPreference).where(UserPreference.user_id == user_id))).scalar_one_or_none()


def _prefs_out(row: UserPreference | None) -> dict[str, Any]:
    if row is None:
        return {
            "theme": DEFAULT_THEME,
            "language": DEFAULT_LANGUAGE,
            "default_landing_page": DEFAULT_LANDING_PAGE,
            "date_format": DEFAULT_DATE_FORMAT,
            "updated_at": None,
        }
    return {
        "theme": row.theme,
        "language": row.language,
        "default_landing_page": row.default_landing_page,
        "date_format": row.date_format,
        "updated_at": row.updated_at,
    }


async def _get_or_create_row(db: AsyncSession, *, org_id: uuid.UUID, user_id: uuid.UUID) -> UserPreference:
    row = await _get_row(db, user_id)
    if row is None:
        row = UserPreference(org_id=org_id, user_id=user_id)
        db.add(row)
        await db.flush()
    return row


async def get_preferences(db: AsyncSession, *, user_id: uuid.UUID) -> dict[str, Any]:
    """The caller's preferences, or the defaults if they never saved any."""
    return _prefs_out(await _get_row(db, user_id))


async def update_preferences(
    db: AsyncSession, *, org_id: uuid.UUID, user_id: uuid.UUID, changes: dict[str, Any]
) -> dict[str, Any]:
    row = await _get_or_create_row(db, org_id=org_id, user_id=user_id)
    for key, value in changes.items():
        if value is not None:
            setattr(row, key, value)
    await db.flush()
    await db.refresh(row)
    return _prefs_out(row)


# ---------------------------------------------------------------------------
# Favorites
# ---------------------------------------------------------------------------


def _href(item_type: str, item_id: str) -> str:
    if item_type == "project":
        return f"/projects/{item_id}"
    if item_type == "book":
        return f"/writing/{item_id}"
    return item_id


def _favorite_out(row: Favorite) -> dict[str, Any]:
    return {
        "id": row.id,
        "item_type": row.item_type,
        "item_id": row.item_id,
        "label": row.label,
        "href": _href(row.item_type, row.item_id),
        "created_at": row.created_at,
    }


def _not_found() -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Item not found")


async def _resolve_item(db: AsyncSession, item_type: str, item_id: str) -> tuple[str, str]:
    """Normalise ``item_id`` and return it with a default label.

    Books and projects must exist in the caller's org: the tenant guard
    filters ``Project``, and a book is reached only through its project.
    """
    if item_type == "page":
        try:
            return _check_app_path(item_id), item_id
        except ValueError as exc:
            raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail=str(exc)) from exc
    try:
        uid = uuid.UUID(item_id)
    except ValueError as exc:
        raise _not_found() from exc
    if item_type == "project":
        title = (
            await db.execute(select(Project.title).where(Project.id == uid, Project.deleted_at.is_(None)))
        ).scalar_one_or_none()
    else:
        title = (
            await db.execute(
                select(Book.title)
                .join(Project, Project.id == Book.project_id)
                .where(Book.id == uid, Book.deleted_at.is_(None), Project.deleted_at.is_(None))
            )
        ).scalar_one_or_none()
    if title is None:
        raise _not_found()
    return str(uid), title


async def list_favorites(db: AsyncSession, *, user_id: uuid.UUID) -> list[dict[str, Any]]:
    rows = (
        (await db.execute(select(Favorite).where(Favorite.user_id == user_id).order_by(Favorite.created_at.desc())))
        .scalars()
        .all()
    )
    return [_favorite_out(r) for r in rows]


async def _find_favorite(db: AsyncSession, user_id: uuid.UUID, item_type: str, item_id: str) -> Favorite | None:
    return (
        await db.execute(
            select(Favorite).where(
                Favorite.user_id == user_id,
                Favorite.item_type == item_type,
                Favorite.item_id == item_id,
            )
        )
    ).scalar_one_or_none()


async def lookup_favorite(db: AsyncSession, *, user_id: uuid.UUID, item_type: str, item_id: str) -> dict[str, Any]:
    key = item_id
    if item_type != "page":
        try:
            key = str(uuid.UUID(item_id))
        except ValueError:
            return {"pinned": False, "favorite": None}
    row = await _find_favorite(db, user_id, item_type, key)
    return {"pinned": row is not None, "favorite": _favorite_out(row) if row else None}


async def add_favorite(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    item_type: str,
    item_id: str,
    label: str | None,
) -> tuple[dict[str, Any], bool]:
    """Pin an item. Idempotent: returns ``(favorite, created)``."""
    key, default_label = await _resolve_item(db, item_type, item_id)
    existing = await _find_favorite(db, user_id, item_type, key)
    if existing is not None:
        return _favorite_out(existing), False

    count = (await db.execute(select(func.count(Favorite.id)).where(Favorite.user_id == user_id))).scalar_one()
    if count >= MAX_FAVORITES_PER_USER:
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"You can pin at most {MAX_FAVORITES_PER_USER} items",
        )

    row = Favorite(
        org_id=org_id,
        user_id=user_id,
        item_type=item_type,
        item_id=key,
        label=(label or "").strip() or default_label[:255],
    )
    try:
        async with db.begin_nested():
            db.add(row)
            await db.flush()
    except IntegrityError:  # a concurrent pin of the same item won the race
        existing = await _find_favorite(db, user_id, item_type, key)
        if existing is None:
            raise
        return _favorite_out(existing), False
    await db.refresh(row)
    return _favorite_out(row), True


async def remove_favorite(db: AsyncSession, *, user_id: uuid.UUID, favorite_id: uuid.UUID) -> None:
    row = (
        await db.execute(select(Favorite).where(Favorite.id == favorite_id, Favorite.user_id == user_id))
    ).scalar_one_or_none()
    if row is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Favorite not found")
    await db.delete(row)
    await db.flush()


# ---------------------------------------------------------------------------
# Onboarding (persisted on User.onboarding_state, String(50))
# ---------------------------------------------------------------------------
#
#   NULL                 -> not_started
#   "in_progress:<step>" -> in_progress at <step>
#   "completed"          -> completed
#   "skipped"            -> skipped


def _decode_onboarding(raw: str | None) -> tuple[str, str | None]:
    if not raw:
        return "not_started", None
    if raw in ("completed", "skipped"):
        return raw, None
    if raw.startswith("in_progress:"):
        step = raw.split(":", 1)[1]
        if step in ("welcome", "project", "kdp", "ai"):
            return "in_progress", step
    # A value written by something else: treat as finished rather than
    # dragging a user back into the wizard.
    return "completed", None


async def _load_user(db: AsyncSession, user_id: uuid.UUID, org_id: uuid.UUID) -> User:
    user = (await db.execute(select(User).where(User.id == user_id, User.org_id == org_id))).scalar_one_or_none()
    if user is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")
    return user


async def get_onboarding(db: AsyncSession, *, org_id: uuid.UUID, user_id: uuid.UUID) -> dict[str, Any]:
    user = await _load_user(db, user_id, org_id)
    state, step = _decode_onboarding(user.onboarding_state)
    row = await _get_row(db, user_id)
    return {"status": state, "step": step, "project_id": row.onboarding_project_id if row else None}


async def save_onboarding(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    state: str,
    step: str | None,
    project_id: uuid.UUID | None,
) -> dict[str, Any]:
    if state == "in_progress" and step is None:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="step is required while in progress"
        )
    if project_id is not None:
        exists = (
            await db.execute(select(Project.id).where(Project.id == project_id, Project.deleted_at.is_(None)))
        ).scalar_one_or_none()
        if exists is None:
            raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Project not found")

    user = await _load_user(db, user_id, org_id)
    user.onboarding_state = f"in_progress:{step}" if state == "in_progress" else state
    if project_id is not None:
        row = await _get_or_create_row(db, org_id=org_id, user_id=user_id)
        row.onboarding_project_id = project_id
    await db.flush()
    return await get_onboarding(db, org_id=org_id, user_id=user_id)
