"""Keyword optimization service for the Product Page Conversion Lab.

Recommends backend keywords for KDP based on genre, title, and current keywords.
"""

from __future__ import annotations

import logging
import uuid

from sqlalchemy.ext.asyncio import AsyncSession

logger = logging.getLogger(__name__)

KEYWORD_VOLUME_UNAVAILABLE = (
    "Search volume and competition are not shown: no keyword-data source is connected, "
    "so the ranking uses relevance only."
)

# Genre-specific candidate phrases. They are candidates only: this module has
# no keyword-data source, so it does not know their search volume or
# competition. (The pools used to carry hard-coded volumes and random title
# volumes; none of those numbers were measured.)
GENRE_KEYWORDS: dict[str, list[str]] = {
    "romance": [
        "romance books",
        "love story",
        "contemporary romance",
        "enemies to lovers",
        "second chance romance",
        "small town romance",
        "steamy romance",
        "romantic comedy",
        "beach reads",
        "feel good books",
        "heartwarming fiction",
        "women fiction",
    ],
    "thriller": [
        "thriller books",
        "psychological thriller",
        "mystery thriller suspense",
        "crime fiction",
        "detective novel",
        "page turner",
        "serial killer thriller",
        "twisty thriller",
        "dark suspense",
        "gripping reads",
    ],
    "non_fiction": [
        "self improvement",
        "personal development",
        "how to guide",
        "business books",
        "productivity",
        "success habits",
        "motivation",
        "leadership",
        "mindset",
        "practical advice",
    ],
    "fantasy": [
        "fantasy books",
        "epic fantasy",
        "magic and wizards",
        "fantasy adventure",
        "sword and sorcery",
        "dark fantasy",
        "fantasy series",
        "world building",
        "chosen one fantasy",
        "mythical creatures",
    ],
}

# Default fallback. "new release", "bestselling author", "must read", "great
# read" and "award winning" were removed: they are claims about the book (or
# time-sensitive), which KDP's keyword guidelines tell authors not to use.
DEFAULT_KEYWORDS = [
    "page turner",
    "book lovers",
    "compelling story",
    "kindle books",
    "fiction books",
]


def _generate_title_keywords(title: str) -> list[str]:
    """Candidate phrases built from the title's longer words, in title order."""
    words = [w.lower() for w in title.split() if len(w) > 3]
    return [f"{word} books" for word in words[:5]]


def _calculate_relevance(keyword: str, title: str, genre: str) -> int:
    """Calculate keyword relevance score 1-5."""
    score = 3  # baseline
    title_lower = title.lower()
    kw_lower = keyword.lower()

    # Keyword appears in title
    if any(w in title_lower for w in kw_lower.split()):
        score += 1
    # Genre match
    if genre.lower().replace("_", " ") in kw_lower:
        score += 1
    # Shorter keywords are generally more relevant
    if len(kw_lower.split()) <= 2:
        score = min(5, score + 1)

    return min(5, max(1, score))


async def optimize_keywords(
    db: AsyncSession,
    org_id: uuid.UUID,
    current_keywords: list[str],
    genre: str,
    title: str,
) -> dict:
    """Recommend optimized keywords for KDP backend.

    Returns recommended keywords with scores and optimal 7 selection.
    """
    # Build pool of candidate keywords
    genre_pool = GENRE_KEYWORDS.get(genre, DEFAULT_KEYWORDS)
    title_pool = _generate_title_keywords(title)
    all_candidates = genre_pool + title_pool + DEFAULT_KEYWORDS

    # Deduplicate, keeping first-seen order
    seen: set[str] = set()
    unique_candidates: list[str] = []
    for kw in all_candidates:
        if kw not in seen:
            seen.add(kw)
            unique_candidates.append(kw)

    # Rank by relevance to the title and genre only. Ties keep pool order, so
    # the same input always gives the same output.
    ranked = sorted(
        enumerate(unique_candidates),
        key=lambda pair: (-_calculate_relevance(pair[1], title, genre), pair[0]),
    )
    scored = [
        {
            "keyword": kw,
            "search_volume": None,
            "competition": None,
            "relevance": _calculate_relevance(kw, title, genre),
            "data_state": "unavailable",
        }
        for _, kw in ranked
    ]

    # Top recommendations (up to 15)
    recommended = scored[:15]

    # Pick optimal 7 for KDP backend
    optimal_seven = [r["keyword"] for r in scored[:7]]

    # Persist to DB
    try:
        from app.modules.product_page_lab.models import KeywordAnalysisRecord

        record = KeywordAnalysisRecord(
            org_id=org_id,
            current_keywords=current_keywords,
            recommended={"keywords": recommended},
            optimal_seven=optimal_seven,
            genre=genre,
        )
        db.add(record)
        await db.flush()
    except Exception:
        logger.warning("Could not persist keyword record; continuing", exc_info=True)

    return {
        "recommended": recommended,
        "optimal_seven": optimal_seven,
        "data_state": "unavailable",
        "data_note": KEYWORD_VOLUME_UNAVAILABLE,
        "analysis_notes": f"Ranked {len(unique_candidates)} candidate keywords for the {genre} genre by relevance "
        f"to your title and genre. {KEYWORD_VOLUME_UNAVAILABLE}",
    }
