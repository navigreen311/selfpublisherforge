"""Tracked competitors, their stored history and reviews, comparison, alerts.

These back the endpoints that used to be stubs (P-18, T-040). Every answer is
built from stored rows of the caller's organisation:

- ``competitor_books`` rows with ``org_id`` set are the org's tracked
  competitors (the table is a plain ``BaseModel``, so every query here names
  ``org_id`` explicitly; the tenant guard does not filter it);
- ``competitor_reviews`` belong to a book and are reached only through an
  owned book;
- ``competitor_alerts`` and ``competitor_analyses`` are tenant tables.

Market data is looked up through market_intelligence (``market_data``) and is
stored only when it comes from a real source. The comparison strategy is the
only LLM call, through the llm_orchestration factory (503 without a key).
"""

from __future__ import annotations

import logging
import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any
from urllib.parse import urlsplit

from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.competitor_finder import market_data
from app.modules.competitor_finder.models import (
    CompetitorAlert,
    CompetitorAnalysis,
    CompetitorBook,
    CompetitorReview,
    GapAnalysisResult,
    OpportunityBlueprint,
    WeaknessSignal,
)
from app.modules.competitor_finder.schemas import (
    AddCompetitorRequest,
    AlertEvent,
    AlertHistoryResponse,
    AlertUpdateRequest,
    AnalysisStatus,
    BsrHistoryResponse,
    BsrPoint,
    CompareRequest,
    ComparisonBook,
    ComparisonResult,
    CompetitorReviewsResponse,
    StoredReview,
    TrackedCompetitor,
    TrackedCompetitorList,
)

logger = logging.getLogger(__name__)

_ASIN = re.compile(r"[A-Z0-9]{10}")
_PERIOD = re.compile(r"(\d{1,4})d")
_URL_ASIN_MARKERS = {"dp", "product", "d", "asin"}
SORT_FIELDS = {"bsr", "price", "rating", "reviews", "title", "added"}
REVIEW_SORTS = {"recent", "helpful", "rating_high", "rating_low"}
REVIEW_SENTIMENTS = {"positive", "neutral", "negative"}
MAX_STRATEGY_WEAKNESSES = 5


def _not_found(what: str) -> AppException:
    return AppException(status_code=404, code="NOT_FOUND", message=f"{what} not found")


# ---------------------------------------------------------------------------
# Identifier parsing
# ---------------------------------------------------------------------------


def normalise_asin(value: str) -> str | None:
    candidate = value.strip().upper()
    return candidate if _ASIN.fullmatch(candidate) else None


def asin_from_url(url: str) -> str | None:
    """Pull the ASIN out of an Amazon product URL (``/dp/<ASIN>`` and friends)."""
    try:
        parts = urlsplit(url.strip())
    except ValueError:
        return None
    if parts.scheme not in ("http", "https") or "amazon." not in (parts.hostname or ""):
        return None
    segments = [s for s in parts.path.split("/") if s]
    for i, seg in enumerate(segments[:-1]):
        if seg.lower() in _URL_ASIN_MARKERS:
            asin = normalise_asin(segments[i + 1])
            if asin:
                return asin
    return None


# ---------------------------------------------------------------------------
# Row -> response helpers
# ---------------------------------------------------------------------------


def _parse_dt(value: Any) -> datetime | None:
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, str):
        try:
            dt = datetime.fromisoformat(value)
        except ValueError:
            return None
    else:
        return None
    return dt if dt.tzinfo else dt.replace(tzinfo=UTC)


def _history_points(book: CompetitorBook) -> list[BsrPoint]:
    raw = book.bsr_history
    items: list[Any] = raw if isinstance(raw, list) else []
    points: list[BsrPoint] = []
    for item in items:
        if not isinstance(item, dict):
            continue
        when = _parse_dt(item.get("date"))
        bsr = item.get("bsr")
        if when is None or not isinstance(bsr, int | float):
            continue
        price = item.get("price")
        points.append(BsrPoint(date=when, bsr=int(bsr), price=float(price) if isinstance(price, int | float) else None))
    points.sort(key=lambda p: p.date)
    return points


def _meta(book: CompetitorBook) -> dict[str, Any]:
    return book.metadata_json if isinstance(book.metadata_json, dict) else {}


def _data_source(book: CompetitorBook) -> str:
    # Rows created before P-18 never recorded where their figures came from.
    value = _meta(book).get("data_source")
    return value if isinstance(value, str) and value else "unrecorded"


def to_tracked(book: CompetitorBook) -> TrackedCompetitor:
    points = _history_points(book)
    change = points[-1].bsr - points[-2].bsr if len(points) >= 2 else None
    meta = _meta(book)
    project = meta.get("project_id")
    return TrackedCompetitor(
        id=book.id,
        asin=book.asin,
        title=book.title,
        author=book.author or None,
        bsr=book.bsr_current,
        bsr_change=change,
        price=float(book.price) if book.price is not None else None,
        rating=book.rating,
        review_count=book.reviews_count,
        category=book.category,
        image_url=book.cover_url,
        project_id=str(project) if project else None,
        data_source=_data_source(book),
        data_note=meta.get("data_note") if isinstance(meta.get("data_note"), str) else None,
        added_at=_parse_dt(meta.get("tracked_at")) or book.created_at,
    )


# ---------------------------------------------------------------------------
# Tracked competitors
# ---------------------------------------------------------------------------


async def get_owned_book(db: AsyncSession, book_id: uuid.UUID, org_id: uuid.UUID) -> CompetitorBook:
    stmt = select(CompetitorBook).where(
        CompetitorBook.id == book_id,
        CompetitorBook.org_id == org_id,
        CompetitorBook.deleted_at.is_(None),
    )
    book = (await db.execute(stmt)).scalar_one_or_none()
    if book is None:
        raise _not_found("Competitor")
    return book


async def add_competitor(db: AsyncSession, org_id: uuid.UUID, req: AddCompetitorRequest) -> TrackedCompetitor:
    """Track a competitor. Looks it up through market_intelligence when it can."""
    marketplace = req.marketplace.upper()
    lookup: market_data.ProductLookup | None = None

    if req.type == "asin":
        asin = normalise_asin(req.identifier)
        if asin is None:
            raise AppException(status_code=422, code="INVALID_ASIN", message="An ASIN is 10 letters or digits.")
    elif req.type == "url":
        asin = asin_from_url(req.identifier)
        if asin is None:
            raise AppException(
                status_code=422,
                code="INVALID_AMAZON_URL",
                message="No ASIN found in that URL; use an Amazon product link (…/dp/<ASIN>).",
            )
    else:
        lookup = await market_data.search_first_asin(req.identifier.strip(), marketplace)
        if not lookup.available:
            raise AppException(
                status_code=503,
                code="MARKET_DATA_UNAVAILABLE",
                message=(
                    "Finding a book by title needs live market data, which is not available: "
                    f"{lookup.reason} Add the book by ASIN or Amazon URL instead."
                ),
            )
        if lookup.product is None:
            raise AppException(status_code=404, code="NOT_FOUND", message="No book matched that title.")
        asin = normalise_asin(str(getattr(lookup.product, "asin", ""))) or ""
        if not asin:
            raise AppException(status_code=404, code="NOT_FOUND", message="No book matched that title.")

    existing = (await db.execute(select(CompetitorBook).where(CompetitorBook.asin == asin))).scalar_one_or_none()
    if existing is not None and existing.org_id == org_id and existing.deleted_at is None:
        raise AppException(status_code=409, code="ALREADY_TRACKED", message="You already track this book.")
    if existing is not None and existing.org_id != org_id:
        # competitor_books.asin is unique across the whole table (migration 001),
        # so a second organisation cannot get its own row for the same ASIN until
        # that constraint becomes (org_id, asin). Escalated; see the PR.
        raise AppException(
            status_code=409,
            code="ASIN_NOT_TRACKABLE",
            message="This book cannot be tracked right now. Please try again later.",
        )

    if req.type != "title":
        lookup = await market_data.lookup_product(asin, marketplace)
    assert lookup is not None  # - set on every branch above

    if lookup.available and lookup.product is None:
        raise AppException(status_code=404, code="NOT_FOUND", message=f"No product {asin} on Amazon {marketplace}.")

    now = datetime.now(UTC)
    meta: dict[str, Any] = {
        "marketplace": marketplace,
        "data_source": lookup.data_source,
        "tracked_at": now.isoformat(),
    }
    if req.project_id:
        meta["project_id"] = str(req.project_id)

    book = existing if existing is not None else CompetitorBook(asin=asin, org_id=org_id, title=asin)
    book.deleted_at = None

    if lookup.available and lookup.product is not None:
        p = lookup.product
        book.title = str(p.title)[:500]
        author = str(getattr(p, "author", "") or "")
        book.author = author[:255] or None
        book.bsr_current = getattr(p, "bsr", None)
        price = getattr(p, "price", None)
        book.price = float(price) if price is not None else None
        book.reviews_count = int(getattr(p, "reviews_count", 0) or 0)
        book.rating = getattr(p, "rating", None)
        book.cover_url = getattr(p, "image_url", None)
        if book.bsr_current is not None:
            first_point: Any = [
                {"date": now.isoformat(), "bsr": book.bsr_current, "price": float(price) if price else None}
            ]
            book.bsr_history = first_point
    else:
        # Nothing real to store: keep only what the author told us.
        book.title = (req.title or "").strip()[:500] or asin
        book.author = None
        book.bsr_current = None
        book.price = None
        book.reviews_count = 0
        book.rating = None
        book.cover_url = None
        book.bsr_history = None
        meta["data_note"] = lookup.reason

    book.metadata_json = meta
    if existing is None:
        db.add(book)
    try:
        await db.flush()
    except IntegrityError as exc:  # concurrent insert of the same ASIN
        raise AppException(status_code=409, code="ALREADY_TRACKED", message="This book is already tracked.") from exc
    await db.refresh(book)
    return to_tracked(book)


async def list_tracked(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    project_id: str | None,
    sort: str,
    order: str,
    page: int,
    limit: int,
) -> TrackedCompetitorList:
    stmt = select(CompetitorBook).where(CompetitorBook.org_id == org_id, CompetitorBook.deleted_at.is_(None))
    books = list((await db.execute(stmt)).scalars().all())
    items = [to_tracked(b) for b in books]
    if project_id:
        items = [i for i in items if i.project_id == project_id]

    def key(i: TrackedCompetitor) -> tuple[bool, Any]:
        value: Any = {
            "bsr": i.bsr,
            "price": i.price,
            "rating": i.rating,
            "reviews": i.review_count,
            "title": i.title.lower(),
            "added": i.added_at,
        }[sort]
        return (value is None, value if value is not None else 0)

    desc = order == "desc"
    present = [i for i in items if key(i)[0] is False]
    missing = [i for i in items if key(i)[0] is True]
    present.sort(key=lambda i: key(i)[1], reverse=desc)
    ordered = present + missing  # unknown values always last
    start = (page - 1) * limit
    return TrackedCompetitorList(competitors=ordered[start : start + limit], total=len(ordered), page=page, limit=limit)


async def remove_competitor(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID) -> None:
    book = await get_owned_book(db, book_id, org_id)
    book.deleted_at = datetime.now(UTC)
    await db.flush()


def parse_period(period: str) -> int | None:
    """``"90d"`` -> 90; ``"all"`` -> None. Raises 422 otherwise."""
    if period == "all":
        return None
    m = _PERIOD.fullmatch(period)
    if not m or int(m.group(1)) == 0:
        raise AppException(status_code=422, code="INVALID_PERIOD", message="period must look like 30d, 90d or all")
    return int(m.group(1))


async def bsr_history(db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID, period: str) -> BsrHistoryResponse:
    days = parse_period(period)
    book = await get_owned_book(db, book_id, org_id)
    points = _history_points(book)
    if days is not None:
        cutoff = datetime.now(UTC) - timedelta(days=days)
        points = [p for p in points if p.date >= cutoff]
    return BsrHistoryResponse(competitor_id=book.id, period=period, data_source=_data_source(book), data=points)


async def competitor_reviews(
    db: AsyncSession,
    org_id: uuid.UUID,
    book_id: uuid.UUID,
    *,
    sort: str,
    sentiment: str | None,
    page: int,
    limit: int,
) -> CompetitorReviewsResponse:
    book = await get_owned_book(db, book_id, org_id)
    base = select(CompetitorReview).where(
        CompetitorReview.competitor_book_id == book.id,
        CompetitorReview.deleted_at.is_(None),
    )
    if sentiment == "positive":
        base = base.where(CompetitorReview.rating >= 4)
    elif sentiment == "negative":
        base = base.where(CompetitorReview.rating <= 2)
    elif sentiment == "neutral":
        base = base.where(CompetitorReview.rating > 2, CompetitorReview.rating < 4)

    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar() or 0
    order_by: tuple[Any, ...] = {
        "recent": (CompetitorReview.review_date.desc().nullslast(), CompetitorReview.created_at.desc()),
        "helpful": (CompetitorReview.helpful_votes.desc(), CompetitorReview.created_at.desc()),
        "rating_high": (CompetitorReview.rating.desc().nullslast(), CompetitorReview.created_at.desc()),
        "rating_low": (CompetitorReview.rating.asc().nullslast(), CompetitorReview.created_at.desc()),
    }[sort]
    rows = (await db.execute(base.order_by(*order_by).offset((page - 1) * limit).limit(limit))).scalars().all()
    return CompetitorReviewsResponse(
        reviews=[
            StoredReview(
                id=r.id,
                reviewer_name=r.reviewer_name,
                rating=r.rating,
                title=r.title,
                review_text=r.review_text,
                review_date=r.review_date,
                verified_purchase=bool(r.verified_purchase),
                helpful_votes=r.helpful_votes or 0,
            )
            for r in rows
        ],
        total=int(total),
        page=page,
        limit=limit,
    )


# ---------------------------------------------------------------------------
# Comparison
# ---------------------------------------------------------------------------


async def _latest_completed_analysis(
    db: AsyncSession, org_id: uuid.UUID, book_id: uuid.UUID
) -> CompetitorAnalysis | None:
    stmt = (
        select(CompetitorAnalysis)
        .where(
            CompetitorAnalysis.org_id == org_id,
            CompetitorAnalysis.book_id == book_id,
            CompetitorAnalysis.status == AnalysisStatus.COMPLETED.value,
        )
        .order_by(CompetitorAnalysis.created_at.desc())
        .limit(1)
    )
    return (await db.execute(stmt)).scalar_one_or_none()


async def compare(db: AsyncSession, org_id: uuid.UUID, req: CompareRequest) -> ComparisonResult:
    if len(set(req.book_ids)) != len(req.book_ids):
        raise AppException(status_code=422, code="DUPLICATE_BOOKS", message="Each book can appear once.")
    books: list[ComparisonBook] = []
    for book_id in req.book_ids:
        book = await get_owned_book(db, book_id, org_id)
        analysis = await _latest_completed_analysis(db, org_id, book.id)
        weaknesses: list[str] = []
        if analysis is not None:
            rows = (
                (
                    await db.execute(
                        select(WeaknessSignal)
                        .where(WeaknessSignal.analysis_id == analysis.id)
                        .order_by(WeaknessSignal.confidence.desc())
                        .limit(MAX_STRATEGY_WEAKNESSES)
                    )
                )
                .scalars()
                .all()
            )
            weaknesses = [w.signal_text for w in rows]
        books.append(
            ComparisonBook(
                id=book.id,
                title=book.title,
                author=book.author or None,
                bsr=book.bsr_current,
                price=float(book.price) if book.price is not None else None,
                reviews_count=book.reviews_count,
                rating=book.rating,
                weaknesses=weaknesses,
                analysis_id=analysis.id if analysis else None,
                is_user_book=req.my_project_id is not None and book.id == req.my_project_id,
            )
        )

    strategy: str | None = None
    if req.generate_strategy:
        strategy = await _generate_strategy(books, org_id)
    return ComparisonResult(books=books, feature_list=[], strategy=strategy)


def _strategy_prompt(books: list[ComparisonBook]) -> str:
    lines = []
    for b in books:
        label = "MY BOOK" if b.is_user_book else "COMPETITOR"
        facts = [
            f"title={b.title!r}",
            f"author={b.author or 'unknown'}",
            f"bsr={b.bsr if b.bsr is not None else 'unknown'}",
            f"price={b.price if b.price is not None else 'unknown'}",
            f"rating={b.rating if b.rating is not None else 'unknown'}",
            f"reviews={b.reviews_count if b.reviews_count is not None else 'unknown'}",
        ]
        weak = "; ".join(b.weaknesses) if b.weaknesses else "none recorded"
        lines.append(f"- {label}: {', '.join(facts)}. Reader-reported weaknesses: {weak}")
    return (
        "Compare these books and write a short positioning strategy (at most 8 bullet points) "
        "for the author's book against the competitors.\n" + "\n".join(lines)
    )


async def _generate_strategy(books: list[ComparisonBook], org_id: uuid.UUID) -> str:
    from app.modules.llm_orchestration.factory import generate_text
    from app.modules.llm_orchestration.schemas import TaskTypeEnum

    return await generate_text(
        _strategy_prompt(books),
        system_prompt=(
            "You are a book-marketing analyst. Use only the facts given. Where a figure is "
            "'unknown', say so instead of estimating it. Do not invent sales or review numbers."
        ),
        task_type=TaskTypeEnum.MARKET_ANALYSIS,
        max_tokens=800,
        org_id=str(org_id),
    )


# ---------------------------------------------------------------------------
# Analyses and gap analyses (read back)
# ---------------------------------------------------------------------------


async def list_analyses(db: AsyncSession, org_id: uuid.UUID, limit: int) -> list[CompetitorAnalysis]:
    stmt = (
        select(CompetitorAnalysis)
        .where(CompetitorAnalysis.org_id == org_id)
        .order_by(CompetitorAnalysis.created_at.desc())
        .limit(limit)
    )
    return list((await db.execute(stmt)).scalars().all())


async def get_analysis_detail(db: AsyncSession, org_id: uuid.UUID, analysis_id: uuid.UUID) -> dict[str, Any]:
    stmt = select(CompetitorAnalysis).where(
        CompetitorAnalysis.id == analysis_id,
        CompetitorAnalysis.org_id == org_id,
    )
    analysis = (await db.execute(stmt)).scalar_one_or_none()
    if analysis is None:
        raise _not_found("Analysis")
    weaknesses = (
        (
            await db.execute(
                select(WeaknessSignal)
                .where(WeaknessSignal.analysis_id == analysis.id)
                .order_by(WeaknessSignal.confidence.desc())
            )
        )
        .scalars()
        .all()
    )
    opportunity = (
        await db.execute(select(OpportunityBlueprint).where(OpportunityBlueprint.analysis_id == analysis.id))
    ).scalar_one_or_none()
    book = (
        await db.execute(
            select(CompetitorBook).where(CompetitorBook.id == analysis.book_id, CompetitorBook.org_id == org_id)
        )
    ).scalar_one_or_none()
    return {
        "analysis": analysis,
        "weaknesses": list(weaknesses),
        "opportunity": opportunity,
        "book": to_tracked(book) if book is not None else None,
    }


async def get_gap_analysis(db: AsyncSession, org_id: uuid.UUID, gap_id: uuid.UUID) -> GapAnalysisResult:
    stmt = select(GapAnalysisResult).where(GapAnalysisResult.id == gap_id, GapAnalysisResult.org_id == org_id)
    gap = (await db.execute(stmt)).scalar_one_or_none()
    if gap is None:
        raise _not_found("Gap analysis")
    return gap


# ---------------------------------------------------------------------------
# Alerts
# ---------------------------------------------------------------------------


async def _owned_alert(db: AsyncSession, org_id: uuid.UUID, alert_id: uuid.UUID) -> CompetitorAlert:
    stmt = select(CompetitorAlert).where(
        CompetitorAlert.id == alert_id,
        CompetitorAlert.org_id == org_id,
        CompetitorAlert.deleted_at.is_(None),
    )
    alert = (await db.execute(stmt)).scalar_one_or_none()
    if alert is None:
        raise _not_found("Alert")
    return alert


async def update_alert(
    db: AsyncSession, org_id: uuid.UUID, alert_id: uuid.UUID, req: AlertUpdateRequest
) -> CompetitorAlert:
    if req.read is None and req.dismissed is None:
        raise AppException(status_code=422, code="NOTHING_TO_UPDATE", message="Send read and/or dismissed.")
    alert = await _owned_alert(db, org_id, alert_id)
    if req.read is not None:
        alert.read = req.read
    if req.dismissed is not None:
        alert.dismissed = req.dismissed
    await db.flush()
    await db.refresh(alert)
    return alert


async def delete_alert(db: AsyncSession, org_id: uuid.UUID, alert_id: uuid.UUID) -> None:
    alert = await _owned_alert(db, org_id, alert_id)
    alert.deleted_at = datetime.now(UTC)
    await db.flush()


async def alert_history(db: AsyncSession, org_id: uuid.UUID, page: int, limit: int) -> AlertHistoryResponse:
    base = select(CompetitorAlert).where(CompetitorAlert.org_id == org_id, CompetitorAlert.deleted_at.is_(None))
    total = (await db.execute(select(func.count()).select_from(base.subquery()))).scalar() or 0
    rows = (
        (await db.execute(base.order_by(CompetitorAlert.created_at.desc()).offset((page - 1) * limit).limit(limit)))
        .scalars()
        .all()
    )
    return AlertHistoryResponse(
        events=[
            AlertEvent(
                id=a.id,
                alert_id=a.id,
                alert_type=a.alert_type,
                severity=a.severity,
                message=a.title if not a.description else f"{a.title}: {a.description}",
                event_data=a.data or {},
                read=a.read,
                dismissed=a.dismissed,
                created_at=a.created_at,
            )
            for a in rows
        ],
        total=int(total),
        page=page,
        limit=limit,
    )
