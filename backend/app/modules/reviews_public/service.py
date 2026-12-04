"""Review widget service (P-07, roadmap P-19).

Two halves, kept apart on purpose:

* **Author side** (``create_widget`` ... ``delete_widget``): called from the
  authenticated review_intelligence router, inside the caller's org context.
* **Public side** (``load_public_widget``): called from the unauthenticated
  ``reviews_public`` router. It has no org context, so its tenant reads run
  inside an explicit, logged ``tenant_bypass`` and every query names the
  widget's own ``org_id``. It returns a :class:`PublicWidget` holding only
  sanitised, opted-in fields -- no ids of any kind, no emails, no profile
  URLs, no reviews the author has not published to the widget.
"""

from __future__ import annotations

import re
import secrets
import uuid
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import and_, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant import tenant_bypass
from app.modules.review_intelligence.books import book_titles, require_book
from app.modules.review_intelligence.models import BookReview
from app.modules.reviews_public.models import ReviewWidget

# 32 random bytes -> 43 url-safe characters. Unguessable; the token is the
# only capability the public surface accepts.
_TOKEN_BYTES = 32
TOKEN_RE = re.compile(r"[A-Za-z0-9_-]{20,64}")

MAX_BODY_CHARS = 1500
MAX_TITLE_CHARS = 200
MAX_NAME_CHARS = 60
MAX_REVIEWS_CAP = 50

# C0/C1 control characters other than tab/newline: stripped from public text.
_CONTROL_RE = re.compile(r"[\x00-\x08\x0b\x0c\x0e-\x1f\x7f-\x9f]")


def new_token() -> str:
    return secrets.token_urlsafe(_TOKEN_BYTES)


# ---------------------------------------------------------------------------
# Author side
# ---------------------------------------------------------------------------


async def list_widgets(db: AsyncSession, org_id: uuid.UUID) -> list[ReviewWidget]:
    stmt = (
        select(ReviewWidget)
        .where(ReviewWidget.org_id == org_id, ReviewWidget.deleted_at.is_(None))
        .order_by(ReviewWidget.created_at.desc())
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_widget(db: AsyncSession, org_id: uuid.UUID, widget_id: uuid.UUID) -> ReviewWidget:
    stmt = select(ReviewWidget).where(
        ReviewWidget.id == widget_id,
        ReviewWidget.org_id == org_id,
        ReviewWidget.deleted_at.is_(None),
    )
    widget = (await db.execute(stmt)).scalar_one_or_none()
    if widget is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Widget not found")
    return widget


async def create_widget(
    db: AsyncSession,
    org_id: uuid.UUID,
    user_id: uuid.UUID | None,
    *,
    book_id: uuid.UUID,
    title: str | None,
    max_reviews: int,
    show_reviewer_name: bool,
    enabled: bool,
) -> ReviewWidget:
    await require_book(db, org_id, book_id)
    existing = await db.execute(
        select(ReviewWidget.id).where(
            ReviewWidget.org_id == org_id,
            ReviewWidget.book_id == book_id,
        )
    )
    if existing.first() is not None:
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This book already has a widget")
    widget = ReviewWidget(
        org_id=org_id,
        book_id=book_id,
        public_token=new_token(),
        enabled=enabled,
        title=title,
        max_reviews=max_reviews,
        show_reviewer_name=show_reviewer_name,
        created_by=user_id,
    )
    db.add(widget)
    try:
        await db.flush()
    except IntegrityError as exc:  # concurrent create for the same book
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This book already has a widget") from exc
    await db.refresh(widget)
    return widget


async def update_widget(
    db: AsyncSession,
    org_id: uuid.UUID,
    widget_id: uuid.UUID,
    changes: dict[str, Any],
    *,
    rotate_token: bool = False,
) -> ReviewWidget:
    widget = await get_widget(db, org_id, widget_id)
    for key in ("title", "max_reviews", "show_reviewer_name", "enabled"):
        if key in changes:
            setattr(widget, key, changes[key])
    if rotate_token:
        widget.public_token = new_token()
    await db.flush()
    await db.refresh(widget)
    return widget


async def delete_widget(db: AsyncSession, org_id: uuid.UUID, widget_id: uuid.UUID) -> None:
    widget = await get_widget(db, org_id, widget_id)
    await db.delete(widget)
    await db.flush()


# ---------------------------------------------------------------------------
# Public side
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class PublicReview:
    rating: float
    title: str | None
    body: str | None
    reviewer_name: str | None
    date: str | None
    source: str
    verified_purchase: bool

    def as_dict(self) -> dict[str, Any]:
        return {
            "rating": self.rating,
            "title": self.title,
            "body": self.body,
            "reviewer_name": self.reviewer_name,
            "date": self.date,
            "source": self.source,
            "verified_purchase": self.verified_purchase,
        }


@dataclass(frozen=True)
class PublicWidget:
    title: str
    book_title: str
    average_rating: float | None
    review_count: int
    reviews: list[PublicReview] = field(default_factory=list)

    def as_dict(self) -> dict[str, Any]:
        return {
            "title": self.title,
            "book_title": self.book_title,
            "average_rating": self.average_rating,
            "review_count": self.review_count,
            "reviews": [r.as_dict() for r in self.reviews],
        }


def clean_text(value: str | None, limit: int) -> str | None:
    """Plain text for the public surface: no control characters, bounded length.

    HTML is NOT stripped or interpreted here -- the widget renders every
    string with ``textContent``, so ``<b>`` shows up as the four characters
    ``<b>``, and the JSON embedding escapes ``<``, ``>`` and ``&``.
    """
    if value is None:
        return None
    text = _CONTROL_RE.sub("", value).strip()
    if not text:
        return None
    if len(text) > limit:
        text = text[: limit - 1].rstrip() + "…"
    return text


def _iso_date(value: datetime | None) -> str | None:
    return value.date().isoformat() if value is not None else None


async def load_public_widget(db: AsyncSession, token: str) -> PublicWidget | None:
    """Return the sanitised public view of the widget, or None (-> 404)."""
    if not TOKEN_RE.fullmatch(token):
        return None
    with tenant_bypass(reason="public review widget: lookup by unguessable token"):
        widget = (
            await db.execute(
                select(ReviewWidget).where(
                    ReviewWidget.public_token == token,
                    ReviewWidget.enabled.is_(True),
                    ReviewWidget.deleted_at.is_(None),
                )
            )
        ).scalar_one_or_none()
        if widget is None:
            return None
        titles = await book_titles(db, widget.org_id, [widget.book_id])
        book_title = titles.get(widget.book_id)
        if book_title is None:  # book deleted or moved out of the org
            return None
        published = and_(
            BookReview.org_id == widget.org_id,
            BookReview.book_id == widget.book_id,
            BookReview.widget_published.is_(True),
            BookReview.is_competitor.is_(False),
            BookReview.deleted_at.is_(None),
        )
        rows = (
            await db.execute(
                select(
                    BookReview.star_rating,
                    BookReview.title,
                    BookReview.body,
                    BookReview.reviewer_name,
                    BookReview.review_date,
                    BookReview.source,
                    BookReview.verified_purchase,
                ).where(published)
            )
        ).all()

    ratings = [float(r.star_rating) for r in rows]
    ordered = sorted(rows, key=lambda r: (r.review_date is None, -(r.review_date.timestamp() if r.review_date else 0)))
    limit = max(1, min(int(widget.max_reviews or 10), MAX_REVIEWS_CAP))
    reviews = [
        PublicReview(
            rating=round(float(r.star_rating), 1),
            title=clean_text(r.title, MAX_TITLE_CHARS),
            body=clean_text(r.body, MAX_BODY_CHARS),
            reviewer_name=clean_text(r.reviewer_name, MAX_NAME_CHARS) if widget.show_reviewer_name else None,
            date=_iso_date(r.review_date),
            source=clean_text(r.source, 40) or "other",
            verified_purchase=bool(r.verified_purchase),
        )
        for r in ordered[:limit]
    ]
    return PublicWidget(
        title=clean_text(widget.title, MAX_TITLE_CHARS) or "Reader reviews",
        book_title=clean_text(book_title, MAX_TITLE_CHARS) or "",
        average_rating=round(sum(ratings) / len(ratings), 2) if ratings else None,
        review_count=len(ratings),
        reviews=reviews,
    )
