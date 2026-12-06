"""SQLAlchemy models for the reviews_public module (P-07, roadmap P-19).

``ReviewWidget`` is the author's explicit opt-in: a book's reviews are served
on the public, unauthenticated widget surface only while the book has an
enabled widget, and then only the reviews the author published to it
(``BookReview.widget_published``). The public URL carries ``public_token`` --
a random, unguessable string -- never the row id, the book id or the org id.
"""

import uuid

from sqlalchemy import Boolean, Index, Integer, String, text
from sqlalchemy.dialects.postgresql import UUID as PG_UUID
from sqlalchemy.orm import Mapped, mapped_column

from app.database import TenantModel


class ReviewWidget(TenantModel):
    """An embeddable review widget for one book."""

    __tablename__ = "review_widgets"

    book_id: Mapped[uuid.UUID] = mapped_column(PG_UUID(as_uuid=True), index=True)
    public_token: Mapped[str] = mapped_column(String(64), unique=True, index=True)
    enabled: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    title: Mapped[str | None] = mapped_column(String(200), nullable=True)
    max_reviews: Mapped[int] = mapped_column(Integer, default=10, server_default=text("10"))
    show_reviewer_name: Mapped[bool] = mapped_column(Boolean, default=True, server_default=text("true"))
    created_by: Mapped[uuid.UUID | None] = mapped_column(PG_UUID(as_uuid=True), nullable=True)

    __table_args__ = (Index("ix_review_widgets_org_book", "org_id", "book_id", unique=True),)
