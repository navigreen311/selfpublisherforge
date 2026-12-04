"""Review ingestion, triage, alert rules and ARC campaign views (P-07).

Ingestion is manual on purpose: there is no store API or scraper behind this
module (Amazon and Goodreads offer no review API to third parties, and
scraping them is against their terms). Reviews come in one at a time
(``POST /reviews``) or as a pasted CSV (``POST /reviews/import``) and are
stored in ``book_reviews``; every computed view reads from there.
"""

from __future__ import annotations

import csv
import io
import uuid
from datetime import UTC, datetime
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from sqlalchemy.orm import selectinload

from app.models.marketing import ARCCampaign, ARCCampaignStatus, ARCRecipientStatus
from app.modules.review_intelligence.books import book_titles, require_book
from app.modules.review_intelligence.models import BookReview, ReviewAlert, ReviewAlertRule
from app.modules.review_intelligence.schemas import (
    ALERT_RULE_CONFIG_KEYS,
    AlertNotification,
    AlertRuleCreate,
    AlertRuleRead,
    AlertRuleUpdate,
    ARCCampaignCreateRequest,
    ARCCampaignView,
    ARCRecipientView,
    ReviewCreate,
    ReviewImportError,
    ReviewImportRequest,
    ReviewImportResult,
    ReviewUpdate,
)

MAX_IMPORT_ROWS = 2000
MAX_IMPORT_ERRORS = 50
_TRUE = {"true", "yes", "y", "1"}
_FALSE = {"false", "no", "n", "0", ""}
DELIVERY_CHANNELS = {"in_app"}


def _not_found(what: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=f"{what} not found")


# ---------------------------------------------------------------------------
# Ingestion
# ---------------------------------------------------------------------------


async def create_review(db: AsyncSession, org_id: uuid.UUID, data: ReviewCreate) -> BookReview:
    await require_book(db, org_id, data.book_id)
    if data.source_review_id and await _existing_source_ids(db, org_id, data.source.value, {data.source_review_id}):
        raise HTTPException(status_code=status.HTTP_409_CONFLICT, detail="This review has already been imported")
    review = BookReview(
        org_id=org_id,
        book_id=data.book_id,
        source=data.source.value,
        source_review_id=data.source_review_id,
        reviewer_name=data.reviewer_name,
        star_rating=data.star_rating,
        title=data.title,
        body=data.body,
        review_date=data.review_date or datetime.now(UTC),
        verified_purchase=data.verified_purchase,
        is_competitor=data.is_competitor,
        helpful_count=0,
    )
    db.add(review)
    await db.flush()
    await db.refresh(review)
    return review


async def _existing_source_ids(db: AsyncSession, org_id: uuid.UUID, source: str, ids: set[str]) -> set[str]:
    if not ids:
        return set()
    stmt = select(BookReview.source_review_id).where(
        BookReview.org_id == org_id,
        BookReview.source == source,
        BookReview.source_review_id.in_(ids),
    )
    return {r[0] for r in (await db.execute(stmt)).all()}


def _parse_bool(value: str) -> bool:
    v = value.strip().lower()
    if v in _TRUE:
        return True
    if v in _FALSE:
        return False
    raise ValueError(f"not a boolean: {value!r}")


def _parse_date(value: str) -> datetime | None:
    v = value.strip()
    if not v:
        return None
    parsed = datetime.fromisoformat(v.replace("Z", "+00:00"))
    return parsed if parsed.tzinfo else parsed.replace(tzinfo=UTC)


def _parse_row(row: dict[str, str]) -> dict[str, Any]:
    raw_rating = (row.get("rating") or row.get("star_rating") or "").strip()
    if not raw_rating:
        raise ValueError("rating is required")
    rating = float(raw_rating)
    if not 0.0 <= rating <= 5.0:
        raise ValueError("rating must be between 0 and 5")
    body = (row.get("body") or row.get("text") or "").strip() or None
    title = (row.get("title") or "").strip() or None
    if body and len(body) > 20000:
        raise ValueError("body is longer than 20000 characters")
    if title and len(title) > 500:
        raise ValueError("title is longer than 500 characters")
    name = (row.get("reviewer_name") or row.get("reviewer") or "").strip() or None
    source_id = (row.get("source_review_id") or row.get("review_id") or "").strip() or None
    return {
        "star_rating": rating,
        "title": title,
        "body": body,
        "reviewer_name": name[:255] if name else None,
        "review_date": _parse_date(row.get("review_date") or row.get("date") or ""),
        "verified_purchase": _parse_bool(row.get("verified_purchase") or ""),
        "source_review_id": source_id[:255] if source_id else None,
    }


async def import_reviews(db: AsyncSession, org_id: uuid.UUID, data: ReviewImportRequest) -> ReviewImportResult:
    await require_book(db, org_id, data.book_id)
    reader = csv.DictReader(io.StringIO(data.csv_text))
    if not reader.fieldnames:
        raise HTTPException(status_code=422, detail="CSV has no header row")
    reader.fieldnames = [f.strip().lower() for f in reader.fieldnames]
    if "rating" not in reader.fieldnames and "star_rating" not in reader.fieldnames:
        raise HTTPException(status_code=422, detail="CSV needs a 'rating' column")

    parsed: list[tuple[int, dict[str, Any]]] = []
    errors: list[ReviewImportError] = []
    for index, row in enumerate(reader, start=2):  # row 1 is the header
        if index - 1 > MAX_IMPORT_ROWS:
            raise HTTPException(
                status_code=413,
                detail=f"At most {MAX_IMPORT_ROWS} rows per import",
            )
        try:
            parsed.append((index, _parse_row({k: (v or "") for k, v in row.items() if isinstance(k, str)})))
        except ValueError as exc:
            if len(errors) < MAX_IMPORT_ERRORS:
                errors.append(ReviewImportError(row=index, error=str(exc)))

    seen = await _existing_source_ids(
        db, org_id, data.source.value, {p["source_review_id"] for _, p in parsed if p["source_review_id"]}
    )
    imported = skipped = 0
    for _, fields in parsed:
        sid = fields["source_review_id"]
        if sid and sid in seen:
            skipped += 1
            continue
        if sid:
            seen.add(sid)
        db.add(
            BookReview(
                org_id=org_id,
                book_id=data.book_id,
                source=data.source.value,
                is_competitor=data.is_competitor,
                helpful_count=0,
                **{**fields, "review_date": fields["review_date"] or datetime.now(UTC)},
            )
        )
        imported += 1
    await db.flush()
    return ReviewImportResult(imported=imported, skipped_duplicates=skipped, errors=errors)


# ---------------------------------------------------------------------------
# Triage
# ---------------------------------------------------------------------------


async def _get_review(db: AsyncSession, org_id: uuid.UUID, review_id: uuid.UUID) -> BookReview:
    stmt = select(BookReview).where(
        BookReview.id == review_id,
        BookReview.org_id == org_id,
        BookReview.deleted_at.is_(None),
    )
    review = (await db.execute(stmt)).scalar_one_or_none()
    if review is None:
        raise _not_found("Review")
    return review


async def update_review(db: AsyncSession, org_id: uuid.UUID, review_id: uuid.UUID, data: ReviewUpdate) -> BookReview:
    review = await _get_review(db, org_id, review_id)
    if data.read is not None:
        review.is_read = data.read
    if data.flagged is not None:
        review.is_flagged = data.flagged
        if not data.flagged:
            review.flag_notes = None
    if data.flag_notes is not None:
        review.flag_notes = data.flag_notes or None
    if data.widget_published is not None:
        if data.widget_published and review.is_competitor:
            raise HTTPException(
                status_code=422,
                detail="Competitor reviews cannot be published to your widget",
            )
        review.widget_published = data.widget_published
    await db.flush()
    await db.refresh(review)
    return review


async def delete_review(db: AsyncSession, org_id: uuid.UUID, review_id: uuid.UUID) -> None:
    review = await _get_review(db, org_id, review_id)
    review.deleted_at = datetime.now(UTC)
    review.widget_published = False
    await db.flush()


# ---------------------------------------------------------------------------
# Alert rules and fired-alert history
# ---------------------------------------------------------------------------


def _check_rule_fields(config: dict[str, float] | None, channels: list[str] | None) -> None:
    if config:
        unknown = set(config) - ALERT_RULE_CONFIG_KEYS
        if unknown:
            raise HTTPException(
                status_code=422,
                detail=f"Unknown config keys: {sorted(unknown)}; allowed: {sorted(ALERT_RULE_CONFIG_KEYS)}",
            )
    if channels is not None:
        unsupported = set(channels) - DELIVERY_CHANNELS
        if unsupported:
            # Only in-app alerts exist; accepting "email" would promise a
            # delivery nothing performs.
            raise HTTPException(
                status_code=422,
                detail=f"Unsupported delivery channels: {sorted(unsupported)}; available: {sorted(DELIVERY_CHANNELS)}",
            )


async def _rule_reads(db: AsyncSession, org_id: uuid.UUID, rules: list[ReviewAlertRule]) -> list[AlertRuleRead]:
    titles = await book_titles(db, org_id, [r.book_id for r in rules if r.book_id])
    out = []
    for rule in rules:
        read = AlertRuleRead.model_validate(rule)
        read.book_title = titles.get(rule.book_id) if rule.book_id else None
        out.append(read)
    return out


async def list_rules(db: AsyncSession, org_id: uuid.UUID) -> list[AlertRuleRead]:
    stmt = (
        select(ReviewAlertRule)
        .where(ReviewAlertRule.org_id == org_id, ReviewAlertRule.deleted_at.is_(None))
        .order_by(ReviewAlertRule.created_at.desc())
    )
    return await _rule_reads(db, org_id, list((await db.execute(stmt)).scalars().all()))


async def create_rule(
    db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID | None, data: AlertRuleCreate
) -> AlertRuleRead:
    _check_rule_fields(data.config, data.delivery_channels)
    if data.book_id is not None:
        await require_book(db, org_id, data.book_id)
    rule = ReviewAlertRule(
        org_id=org_id,
        book_id=data.book_id,
        alert_type=data.alert_type.value,
        config=dict(data.config),
        delivery_channels=list(data.delivery_channels),
        active=data.active,
        created_by=user_id,
    )
    db.add(rule)
    await db.flush()
    await db.refresh(rule)
    return (await _rule_reads(db, org_id, [rule]))[0]


async def _get_rule(db: AsyncSession, org_id: uuid.UUID, rule_id: uuid.UUID) -> ReviewAlertRule:
    stmt = select(ReviewAlertRule).where(
        ReviewAlertRule.id == rule_id,
        ReviewAlertRule.org_id == org_id,
        ReviewAlertRule.deleted_at.is_(None),
    )
    rule = (await db.execute(stmt)).scalar_one_or_none()
    if rule is None:
        raise _not_found("Alert rule")
    return rule


async def update_rule(db: AsyncSession, org_id: uuid.UUID, rule_id: uuid.UUID, data: AlertRuleUpdate) -> AlertRuleRead:
    rule = await _get_rule(db, org_id, rule_id)
    _check_rule_fields(data.config, data.delivery_channels)
    if data.config is not None:
        rule.config = dict(data.config)
    if data.delivery_channels is not None:
        rule.delivery_channels = list(data.delivery_channels)
    if data.active is not None:
        rule.active = data.active
    await db.flush()
    await db.refresh(rule)
    return (await _rule_reads(db, org_id, [rule]))[0]


async def delete_rule(db: AsyncSession, org_id: uuid.UUID, rule_id: uuid.UUID) -> None:
    rule = await _get_rule(db, org_id, rule_id)
    rule.deleted_at = datetime.now(UTC)
    await db.flush()


async def alert_history(db: AsyncSession, org_id: uuid.UUID, limit: int = 50) -> list[AlertNotification]:
    stmt = (
        select(ReviewAlert)
        .where(ReviewAlert.org_id == org_id, ReviewAlert.deleted_at.is_(None))
        .order_by(ReviewAlert.created_at.desc())
        .limit(limit)
    )
    alerts = list((await db.execute(stmt)).scalars().all())
    titles = await book_titles(db, org_id, [a.book_id for a in alerts])
    return [
        AlertNotification(
            id=a.id,
            alert_type=a.alert_type,
            title=a.title,
            message=a.description,
            book_id=a.book_id,
            book_title=titles.get(a.book_id),
            severity=a.severity,
            read=bool(a.is_acknowledged),
            created_at=a.created_at,
        )
        for a in alerts
    ]


# ---------------------------------------------------------------------------
# ARC campaigns (stored in the marketing module's arc_campaigns table)
# ---------------------------------------------------------------------------

_ARC_STATUS_VIEW = {
    ARCCampaignStatus.DRAFT: "draft",
    ARCCampaignStatus.ACTIVE: "active",
    ARCCampaignStatus.SENDING: "active",
    ARCCampaignStatus.COMPLETED: "completed",
    ARCCampaignStatus.ARCHIVED: "completed",
}


def _arc_view(campaign: ARCCampaign) -> ARCCampaignView:
    recipients = list(campaign.recipients or [])
    return ARCCampaignView(
        id=campaign.id,
        book_id=campaign.book_id,
        name=campaign.name,
        status=_ARC_STATUS_VIEW.get(campaign.status, "draft"),
        copies_sent=int(campaign.sent_copies or 0),
        reviews_received=sum(1 for r in recipients if r.status == ARCRecipientStatus.REVIEWED),
        deadline=campaign.deadline,
        recipients=[
            ARCRecipientView(
                name=r.name,
                email=r.email,
                sent_at=r.sent_at,
                reviewed=r.status == ARCRecipientStatus.REVIEWED,
            )
            for r in recipients
        ],
        created_at=campaign.created_at,
    )


async def list_arc_campaigns(db: AsyncSession, org_id: uuid.UUID, limit: int = 100) -> list[ARCCampaignView]:
    stmt = (
        select(ARCCampaign)
        .where(ARCCampaign.org_id == org_id, ARCCampaign.deleted_at.is_(None))
        .options(selectinload(ARCCampaign.recipients))
        .order_by(ARCCampaign.created_at.desc())
        .limit(limit)
    )
    return [_arc_view(c) for c in (await db.execute(stmt)).scalars().all()]


async def create_arc_campaign(
    db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, data: ARCCampaignCreateRequest
) -> ARCCampaignView:
    await require_book(db, org_id, data.book_id)
    campaign = ARCCampaign(
        org_id=org_id,
        book_id=data.book_id,
        name=data.name,
        deadline=data.deadline,
        status=ARCCampaignStatus.DRAFT,
        total_copies=0,
        sent_copies=0,
        reviews_received=0,
        created_by=user_id,
    )
    db.add(campaign)
    await db.flush()
    stmt = (
        select(ARCCampaign)
        .where(ARCCampaign.id == campaign.id, ARCCampaign.org_id == org_id)
        .options(selectinload(ARCCampaign.recipients))
        .execution_options(populate_existing=True)
    )
    return _arc_view((await db.execute(stmt)).scalar_one())
