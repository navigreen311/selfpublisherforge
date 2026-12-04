"""Fixtures for the P-07 review tests (widget + review intelligence)."""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from typing import Any

import pytest_asyncio

from app.core.tenant import tenant_bypass

API = "/api/v1/reviews"
PUBLIC = "/api/v1/public/reviews"


async def seed_book(db, org_id: uuid.UUID, title: str = "A Book") -> uuid.UUID:
    from app.models.project import Book, Project, ProjectType

    project = Project(id=uuid.uuid4(), org_id=org_id, title=f"Project for {title}", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title=title)
    db.add(book)
    await db.flush()
    await db.commit()
    return book.id


async def seed_review(db, org_id: uuid.UUID, book_id: uuid.UUID, **kw: Any):
    from app.modules.review_intelligence.models import BookReview

    fields: dict[str, Any] = {
        "source": "amazon",
        "star_rating": 4.0,
        "body": "A fine read",
        "review_date": datetime.now(UTC),
        "helpful_count": 0,
        "is_competitor": False,
        "verified_purchase": False,
    }
    fields.update(kw)
    review = BookReview(id=uuid.uuid4(), org_id=org_id, book_id=book_id, **fields)
    with tenant_bypass("pytest: seed review"):
        db.add(review)
        await db.flush()
        await db.commit()
    return review


@pytest_asyncio.fixture
async def book_a(db_session, org_a) -> uuid.UUID:
    return await seed_book(db_session, org_a.org_id, "Org A's Novel")


@pytest_asyncio.fixture
async def book_b(db_session, org_b) -> uuid.UUID:
    return await seed_book(db_session, org_b.org_id, "Org B's Novel")
