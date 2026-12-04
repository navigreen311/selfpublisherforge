"""Computed review views (P-07): stats, sentiment trend, insights, per-book summaries.

Everything here is derived from the org's stored ``book_reviews`` rows -- no
constants, no genre benchmarks (there is no genre data source behind this
module, so the old ``genre_avg`` fields are gone rather than invented).
Competitor reviews are excluded throughout: these are views of the author's
own books.

Sentiment numbers come only from reviews that have been analysed
(``POST /reviews/analyze``); each response says how many that is, so the UI
can tell "no positive reviews" apart from "not analysed yet".
"""

from __future__ import annotations

import re
import uuid
from collections import Counter, defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.review_intelligence.books import book_titles
from app.modules.review_intelligence.models import BookReview
from app.modules.review_intelligence.schemas import (
    BookReviewSummary,
    InsightTheme,
    KeywordCloudItem,
    ReviewInsightsResponse,
    ReviewStats,
    SentimentLabel,
    SentimentTrendPoint,
    SentimentTrendResponse,
    ThemeItem,
    WeeklyCount,
)

PERIOD_MONTHS: dict[str, int | None] = {"3m": 3, "6m": 6, "12m": 12, "all": None}
MAX_TREND_MONTHS = 120
VELOCITY_WEEKS = 4

_WORD_RE = re.compile(r"[a-z][a-z']{2,30}")
_STOPWORDS = frozenset(
    """the and for that this with was but not you are his her she they them have had has from
    one all were what when there their out about would could which been more some into than
    then just like very really book books read reading story author its it's i'm i've don't
    didn't can't also much many will who how get got even only other over such because
    being after before where while these those your our him himself herself here every
    did does doing done made make makes any each most well still way through""".split()
)


@dataclass(frozen=True)
class _Row:
    book_id: uuid.UUID
    rating: float
    when: datetime
    sentiment: str | None
    score: float | None
    themes: list[str]
    body: str
    is_read: bool


def _aware(value: datetime) -> datetime:
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _theme_list(raw: Any) -> list[str]:
    if isinstance(raw, dict):
        items = raw.get("themes") or []
        return [str(t).strip().lower().replace(" ", "_") for t in items if str(t).strip()][:10]
    return []


async def _load_rows(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID | None = None) -> list[_Row]:
    stmt = select(
        BookReview.book_id,
        BookReview.star_rating,
        BookReview.review_date,
        BookReview.created_at,
        BookReview.sentiment,
        BookReview.sentiment_score,
        BookReview.themes,
        BookReview.body,
        BookReview.is_read,
    ).where(
        BookReview.org_id == org_id,
        BookReview.deleted_at.is_(None),
        BookReview.is_competitor.is_(False),
    )
    if book_id is not None:
        stmt = stmt.where(BookReview.book_id == book_id)
    out: list[_Row] = []
    now = datetime.now(UTC)
    for r in (await db.execute(stmt)).all():
        when = r.review_date or r.created_at or now
        out.append(
            _Row(
                book_id=r.book_id,
                rating=float(r.star_rating),
                when=_aware(when),
                sentiment=r.sentiment,
                score=float(r.sentiment_score) if r.sentiment_score is not None else None,
                themes=_theme_list(r.themes),
                body=r.body or "",
                is_read=bool(r.is_read),
            )
        )
    return out


def _month_start(value: datetime) -> datetime:
    return value.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


def _prev_month(value: datetime) -> datetime:
    return (value - timedelta(days=1)).replace(day=1)


def _sentiment_score(rows: Sequence[_Row]) -> int | None:
    """Mean stored sentiment score (-1..1) mapped to 0..100, or None if nothing is analysed."""
    scores = [r.score for r in rows if r.score is not None]
    if not scores:
        return None
    return round((sum(scores) / len(scores) + 1.0) * 50)


def _velocity(rows: Sequence[_Row], now: datetime) -> float:
    since = now - timedelta(weeks=VELOCITY_WEEKS)
    return round(sum(1 for r in rows if r.when >= since) / VELOCITY_WEEKS, 2)


def _bucket(rating: float) -> str:
    return str(max(1, min(5, int(rating + 0.5))))


# ---------------------------------------------------------------------------
# Stats
# ---------------------------------------------------------------------------


async def compute_stats(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID | None = None) -> ReviewStats:
    rows = await _load_rows(db, org_id, book_id)
    now = datetime.now(UTC)
    month = _month_start(now)
    last = _prev_month(month)
    this_month = sum(1 for r in rows if r.when >= month)
    last_month = sum(1 for r in rows if last <= r.when < month)
    distribution = {str(i): 0 for i in range(1, 6)}
    for r in rows:
        distribution[_bucket(r.rating)] += 1
    return ReviewStats(
        total=len(rows),
        analyzed_count=sum(1 for r in rows if r.sentiment is not None),
        avg_rating=round(sum(r.rating for r in rows) / len(rows), 2) if rows else None,
        this_month=this_month,
        last_month=last_month,
        this_month_change_pct=round((this_month - last_month) / last_month * 100, 1) if last_month else None,
        sentiment_score=_sentiment_score(rows),
        velocity=_velocity(rows, now),
        needs_attention=sum(1 for r in rows if r.rating <= 2.0 and not r.is_read),
        book_count=len({r.book_id for r in rows}),
        rating_distribution=distribution,
    )


# ---------------------------------------------------------------------------
# Sentiment trend
# ---------------------------------------------------------------------------


async def compute_sentiment_trend(
    db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID | None = None, period: str = "6m"
) -> SentimentTrendResponse:
    if period not in PERIOD_MONTHS:
        raise ValueError(f"period must be one of {sorted(PERIOD_MONTHS)}")
    rows = await _load_rows(db, org_id, book_id)
    now = datetime.now(UTC)
    current = _month_start(now)
    months = PERIOD_MONTHS[period]
    if months is None:
        start = _month_start(min(r.when for r in rows)) if rows else current
    else:
        start = current
        for _ in range(months - 1):
            start = _prev_month(start)

    keys: list[str] = []
    cursor = current
    while cursor >= start and len(keys) < MAX_TREND_MONTHS:
        keys.append(cursor.strftime("%Y-%m"))
        cursor = _prev_month(cursor)
    keys.reverse()

    grouped: dict[str, list[_Row]] = defaultdict(list)
    for r in rows:
        grouped[r.when.strftime("%Y-%m")].append(r)

    data = []
    for key in keys:
        bucket = grouped.get(key, [])
        data.append(
            SentimentTrendPoint(
                date=key,
                review_count=len(bucket),
                avg_rating=round(sum(r.rating for r in bucket) / len(bucket), 2) if bucket else None,
                sentiment_score=_sentiment_score(bucket),
            )
        )
    return SentimentTrendResponse(period=period, data=data)


# ---------------------------------------------------------------------------
# Insights
# ---------------------------------------------------------------------------


def _theme_counters(rows: Sequence[_Row]) -> tuple[Counter[str], Counter[str]]:
    positive: Counter[str] = Counter()
    negative: Counter[str] = Counter()
    for r in rows:
        if r.sentiment == SentimentLabel.POSITIVE.value:
            positive.update(set(r.themes))
        elif r.sentiment == SentimentLabel.NEGATIVE.value:
            negative.update(set(r.themes))
    return positive, negative


def _keyword_cloud(rows: Sequence[_Row], limit: int = 40) -> list[KeywordCloudItem]:
    doc_freq: Counter[str] = Counter()
    pos: Counter[str] = Counter()
    neg: Counter[str] = Counter()
    for r in rows:
        words = {w.strip("'") for w in _WORD_RE.findall(r.body[:5000].lower())}
        words = {w for w in words if len(w) >= 3 and w not in _STOPWORDS}
        doc_freq.update(words)
        # Star rating is the reader's own verdict; use it to colour the word.
        if r.rating >= 4.0:
            pos.update(words)
        elif r.rating <= 2.0:
            neg.update(words)
    items = []
    for word, count in doc_freq.most_common(limit):
        if pos[word] > neg[word]:
            label = SentimentLabel.POSITIVE
        elif neg[word] > pos[word]:
            label = SentimentLabel.NEGATIVE
        else:
            label = SentimentLabel.NEUTRAL
        items.append(KeywordCloudItem(text=word, value=count, sentiment=label))
    return items


def _weekly_counts(rows: Sequence[_Row], now: datetime, weeks: int = 8) -> list[WeeklyCount]:
    today = now.replace(hour=0, minute=0, second=0, microsecond=0)
    this_week = today - timedelta(days=today.weekday())
    out = []
    for i in range(weeks - 1, -1, -1):
        start = this_week - timedelta(weeks=i)
        end = start + timedelta(weeks=1)
        out.append(WeeklyCount(week=start.date().isoformat(), count=sum(1 for r in rows if start <= r.when < end)))
    return out


async def compute_insights(
    db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID | None = None
) -> ReviewInsightsResponse:
    from app.modules.review_intelligence.service import _generate_insights

    rows = await _load_rows(db, org_id, book_id)
    now = datetime.now(UTC)
    analyzed = [r for r in rows if r.sentiment is not None]
    positive, negative = _theme_counters(analyzed)

    action_items: list[str] = []
    if analyzed:
        counts = Counter(r.sentiment for r in analyzed)
        theme_items = [
            ThemeItem(theme=t, count=c, sentiment=SentimentLabel.POSITIVE) for t, c in positive.most_common(3)
        ]
        theme_items += [
            ThemeItem(theme=t, count=c, sentiment=SentimentLabel.NEGATIVE) for t, c in negative.most_common(3)
        ]
        theme_items.sort(key=lambda t: t.count, reverse=True)
        action_items = _generate_insights(
            counts.get("positive", 0),
            counts.get("negative", 0),
            counts.get("neutral", 0),
            len(analyzed),
            theme_items,
        )

    return ReviewInsightsResponse(
        total_reviews=len(rows),
        analyzed_count=len(analyzed),
        positive_themes=[
            InsightTheme(theme=t, count=c, sentiment=SentimentLabel.POSITIVE) for t, c in positive.most_common(8)
        ],
        negative_themes=[
            InsightTheme(theme=t, count=c, sentiment=SentimentLabel.NEGATIVE) for t, c in negative.most_common(8)
        ],
        keyword_cloud=_keyword_cloud(rows),
        action_items=action_items,
        velocity_data=_weekly_counts(rows, now),
        computed_at=now,
    )


# ---------------------------------------------------------------------------
# Per-book summaries
# ---------------------------------------------------------------------------


async def compute_book_summaries(db: AsyncSession, org_id: uuid.UUID) -> list[BookReviewSummary]:
    rows = await _load_rows(db, org_id)
    now = datetime.now(UTC)
    month = _month_start(now)
    by_book: dict[uuid.UUID, list[_Row]] = defaultdict(list)
    for r in rows:
        by_book[r.book_id].append(r)
    titles = await book_titles(db, org_id, by_book.keys())

    summaries = []
    for book_id, book_rows in by_book.items():
        analyzed = [r for r in book_rows if r.sentiment is not None]
        positive, negative = _theme_counters(analyzed)
        pos_count = sum(1 for r in analyzed if r.sentiment == SentimentLabel.POSITIVE.value)
        summaries.append(
            BookReviewSummary(
                book_id=book_id,
                title=titles.get(book_id),
                rating=round(sum(r.rating for r in book_rows) / len(book_rows), 2),
                review_count=len(book_rows),
                sentiment_score=_sentiment_score(book_rows),
                velocity=_velocity(book_rows, now),
                this_month=sum(1 for r in book_rows if r.when >= month),
                positive_themes=[t for t, _ in positive.most_common(3)],
                negative_themes=[t for t, _ in negative.most_common(3)],
                positive_pct=round(pos_count / len(analyzed) * 100, 1) if analyzed else None,
            )
        )
    summaries.sort(key=lambda s: s.review_count, reverse=True)
    return summaries
