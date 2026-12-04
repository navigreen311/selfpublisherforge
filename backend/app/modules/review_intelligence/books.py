"""Book ownership helpers for the review modules.

``Book`` is not a tenant table; it belongs to an org through its project.
Every review endpoint that takes a ``book_id`` from the caller checks it here
first, so an id from another org answers 404 instead of quietly creating rows
that point at someone else's book.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Book, Project


async def book_titles(db: AsyncSession, org_id: uuid.UUID, book_ids: Iterable[uuid.UUID]) -> dict[uuid.UUID, str]:
    """Return ``{book_id: title}`` for the ids that are live books of *org_id*."""
    ids = {uuid.UUID(str(b)) for b in book_ids}
    if not ids:
        return {}
    stmt = (
        select(Book.id, Book.title)
        .join(Project, Project.id == Book.project_id)
        .where(
            Book.id.in_(ids),
            Project.org_id == org_id,
            Book.deleted_at.is_(None),
            Project.deleted_at.is_(None),
        )
    )
    rows = (await db.execute(stmt)).all()
    return {row[0]: row[1] for row in rows}


async def require_book(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID) -> str:
    """Return the book's title, or raise 404 when it is not a live book of *org_id*."""
    titles = await book_titles(db, org_id, [book_id])
    title = titles.get(uuid.UUID(str(book_id)))
    if title is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Book not found")
    return title
