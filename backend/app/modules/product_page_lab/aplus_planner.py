"""A+ content planner for the Product Page Conversion Lab.

Generates structured A+ content module plans for Amazon listings.
"""

from __future__ import annotations

import logging
import uuid
from typing import Any

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

# Default A+ module specifications
DEFAULT_MODULES = [
    {
        "module_type": "hero_banner",
        "title": "Hero Banner",
        "content": "A compelling hero image with a powerful tagline that captures the essence of your book. Use a high-quality lifestyle or thematic image.",
        "image_spec": {"width": 970, "height": 600},
        "ai_copy": "",
    },
    {
        "module_type": "comparison_chart",
        "title": "Comparison Chart",
        "content": "Compare your book's features against common reader expectations. Highlight what makes your book unique: length, depth, approach, bonuses.",
        "image_spec": {"width": 970, "height": 400},
        "ai_copy": "",
    },
    {
        "module_type": "feature_grid",
        "title": "3-Column Feature Grid",
        "content": "Showcase three key selling points with icons or images. Each column: 300x300 image + headline + short description.",
        "image_spec": {"width": 300, "height": 300},
        "ai_copy": "",
    },
    {
        "module_type": "author_story",
        "title": "Author Story",
        "content": "Share your author journey, credentials, or personal connection to the topic. Build trust and relatability with readers.",
        "image_spec": {"width": 970, "height": 600},
        "ai_copy": "",
    },
    {
        "module_type": "social_proof",
        "title": "Social Proof Banner",
        "content": "Feature real reader reviews, awards, or media mentions -- quoted exactly, never invented. Use star ratings and pull quotes for visual impact.",
        "image_spec": {"width": 970, "height": 400},
        "ai_copy": "",
    },
]


SOCIAL_PROOF_PLACEHOLDER = (
    "[ADD REAL SOCIAL PROOF - replace this text before publishing. Paste a quote from a genuine "
    "review of this book (with the reviewer's name or source as it appears), a real award, or a "
    "real media mention. Never invent or paraphrase a review: fabricated reviews and testimonials "
    "are prohibited by Amazon and by consumer-protection law.]"
)

# How many review quotes the social-proof module may use, and their length.
_MAX_QUOTES = 3
_MAX_QUOTE_CHARS = 200
_MIN_STARS = 4.0


def _generate_module_copy(module_type: str, book_title: str, genre: str) -> str:
    """Draft copy for each module type.

    The drafts describe the book; they make no claim about readers, sales,
    reviews or the author's credentials, because the planner knows none of
    those. ``social_proof`` is not drafted here: it is built from the
    author's real reviews (see ``_social_proof_copy``).
    """
    copy_templates = {
        "hero_banner": f'Discover "{book_title}" — a {genre} book. [Add your one-line hook: what the reader gets from this book.]',
        "comparison_chart": f"See what {book_title} covers: list the topics, format, length and any bonus material the book really includes.",
        "feature_grid": f"Why read {book_title}: [key benefit 1] | [key benefit 2] | [key benefit 3]. Replace each with a real feature of the book.",
        "author_story": f"[Author story - write in your own words: your real background, why you wrote {book_title}, and what readers will get from it.]",
    }
    return copy_templates.get(module_type, f"Content for {module_type} module of {book_title}.")


def _quote(body: str) -> str:
    text = " ".join(body.split())
    if len(text) <= _MAX_QUOTE_CHARS:
        return text
    cut = text[:_MAX_QUOTE_CHARS].rsplit(" ", 1)[0]
    return cut + "…"


async def _social_proof_copy(
    db: AsyncSession,
    org_id: uuid.UUID,
    book_id: uuid.UUID | None,
) -> tuple[str, str, list[str]]:
    """Return (copy, data_state, review_ids) for the social-proof module.

    Reads the book's own stored reviews (review_intelligence, read only):
    the org's non-competitor reviews of this book with at least four stars
    and a body, most helpful first. Quotes are verbatim (trimmed to
    ``_MAX_QUOTE_CHARS``) and attributed to their source. With no book or
    no such review, the module is a clearly marked placeholder the author
    must replace -- never an invented quote.
    """
    if book_id is None:
        return SOCIAL_PROOF_PLACEHOLDER, "placeholder", []

    from sqlalchemy import select

    from app.modules.review_intelligence.models import BookReview

    stmt = (
        select(BookReview)
        .where(
            BookReview.org_id == org_id,
            BookReview.book_id == book_id,
            BookReview.is_competitor.is_(False),
            BookReview.star_rating >= _MIN_STARS,
            BookReview.body.is_not(None),
            BookReview.body != "",
            BookReview.deleted_at.is_(None),
        )
        .order_by(
            BookReview.helpful_count.desc(),
            BookReview.star_rating.desc(),
            BookReview.id,
        )
        .limit(_MAX_QUOTES)
    )
    reviews = list((await db.execute(stmt)).scalars().all())
    if not reviews:
        return SOCIAL_PROOF_PLACEHOLDER, "placeholder", []

    parts = []
    for review in reviews:
        who = review.reviewer_name.strip() if review.reviewer_name and review.reviewer_name.strip() else "A reader"
        source = (review.source or "").strip().title() or "a review site"
        stars = f"{review.star_rating:g}-star"
        parts.append(f'"{_quote(review.body or "")}" — {who}, {stars} review on {source}')
    return " ".join(parts), "from_reviews", [str(r.id) for r in reviews]


def _coerce_uuid(value: uuid.UUID | str | None) -> uuid.UUID | None:
    if value is None or isinstance(value, uuid.UUID):
        return value
    try:
        return uuid.UUID(str(value))
    except ValueError:
        return None


async def generate_aplus_plan(
    db: AsyncSession,
    org_id: uuid.UUID,
    book_title: str = "",
    genre: str = "other",
    book_id: uuid.UUID | str | None = None,
) -> dict:
    """Generate an A+ content plan with 5 default modules.

    Returns a structured plan with module specs, suggested copy, and image
    dimensions. The social-proof module quotes the book's real reviews or is
    a marked placeholder (see ``_social_proof_copy``).
    """
    book_uuid = _coerce_uuid(book_id)
    social_copy, social_state, review_ids = await _social_proof_copy(db, org_id, book_uuid)

    modules: list[dict[str, Any]] = []
    for template in DEFAULT_MODULES:
        module: dict[str, Any] = dict(template)
        if module["module_type"] == "social_proof":
            module["ai_copy"] = social_copy
            module["data_state"] = social_state
            module["source_review_ids"] = review_ids
        else:
            module["ai_copy"] = _generate_module_copy(str(module["module_type"]), book_title or "Your Book", genre)
        modules.append(module)

    # Persist to DB
    plan_id = None
    try:
        from app.modules.product_page_lab.models import APlusPlan

        plan = APlusPlan(
            org_id=org_id,
            book_id=book_uuid,
            modules=modules,
            status="draft",
        )
        db.add(plan)
        await db.flush()
        await db.refresh(plan)
        plan_id = str(plan.id)
    except Exception:
        # Swallowing this hides a real persistence failure, so record it.
        logger.warning("Could not persist A+ plan; continuing without an id", exc_info=True)

    return {
        "id": plan_id,
        "modules": modules,
        "status": "draft",
    }


async def get_aplus_plans(db: AsyncSession, org_id: uuid.UUID) -> list[dict]:
    """List all A+ plans for an organization."""
    try:
        from sqlalchemy import select

        from app.modules.product_page_lab.models import APlusPlan

        stmt = (
            select(APlusPlan)
            .where(
                APlusPlan.org_id == org_id,
                APlusPlan.deleted_at.is_(None),
            )
            .order_by(APlusPlan.created_at.desc())
        )
        result = await db.execute(stmt)
        plans = result.scalars().all()
        return [
            {
                "id": str(p.id),
                "book_id": str(p.book_id) if p.book_id else None,
                "modules": p.modules,
                "status": p.status,
                "created_at": p.created_at.isoformat(),
            }
            for p in plans
        ]
    except Exception:
        return []


async def get_aplus_plan(db: AsyncSession, plan_id: uuid.UUID, org_id: uuid.UUID) -> dict | None:
    """Get a single A+ plan by ID."""
    try:
        from sqlalchemy import select

        from app.modules.product_page_lab.models import APlusPlan

        stmt = select(APlusPlan).where(
            APlusPlan.id == plan_id,
            APlusPlan.org_id == org_id,
        )
        result = await db.execute(stmt)
        plan = result.scalar_one_or_none()
        if not plan:
            return None
        return {
            "id": str(plan.id),
            "book_id": str(plan.book_id) if plan.book_id else None,
            "modules": plan.modules,
            "status": plan.status,
            "created_at": plan.created_at.isoformat(),
        }
    except Exception:
        return None
