"""FastAPI router for Review Intelligence endpoints."""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.dependencies import get_current_user, require_role
from app.core.pagination import PaginatedResponse
from app.database import get_db
from app.modules.review_intelligence import generation, intelligence, manage
from app.modules.review_intelligence.books import book_titles
from app.modules.review_intelligence.schemas import (
    AcquisitionTipsRequest,
    AcquisitionTipsResponse,
    AlertAcknowledgeRequest,
    AlertListParams,
    AlertNotification,
    AlertRuleCreate,
    AlertRuleRead,
    AlertRuleUpdate,
    AlertSeverity,
    AlertType,
    ARCCampaignCreateRequest,
    ARCCampaignView,
    BackMatterRequest,
    BackMatterResponse,
    BatchAnalysisRequest,
    BatchAnalysisResponse,
    BookReviewSummary,
    EmailSequenceRequest,
    EmailSequenceResponse,
    InsightSummaryRequest,
    InsightSummaryResponse,
    ReputationHealthMetrics,
    ReviewAlertRead,
    ReviewCreate,
    ReviewImportRequest,
    ReviewImportResult,
    ReviewInsightsResponse,
    ReviewListParams,
    ReviewSource,
    ReviewStats,
    ReviewTriageRead,
    ReviewUpdate,
    SentimentBreakdown,
    SentimentLabel,
    SentimentTrendResponse,
    VelocityPeriod,
    VelocityReport,
    WidgetCreate,
    WidgetRead,
    WidgetUpdate,
)
from app.modules.review_intelligence.service import (
    acknowledge_alert,
    analyze_reviews_batch,
    compute_reputation_score,
    generate_acquisition_tips,
    get_reviews_for_book,
    get_sentiment_breakdown,
    list_alerts,
    list_reviews,
)
from app.modules.review_intelligence.velocity import compute_velocity_from_snapshots
from app.modules.reviews_public import service as widget_service

router = APIRouter()

# D-3: the write vocabulary (module-local, as projects/router.py does).
WRITE_ROLES = ("owner", "admin", "editor", "writer")


@router.get(
    "",
    response_model=PaginatedResponse[ReviewTriageRead],
    summary="List reviews",
    description="List reviews for the organization's books with optional filters.",
)
async def list_reviews_endpoint(
    cursor: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    source: ReviewSource | None = Query(None),
    min_rating: float | None = Query(None, ge=0.0, le=5.0),
    max_rating: float | None = Query(None, ge=0.0, le=5.0),
    sentiment: SentimentLabel | None = Query(None),
    is_competitor: bool | None = Query(None),
    book_id: UUID | None = Query(None),
    sort_by: str = Query("review_date"),
    sort_dir: str = Query("desc"),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List reviews for org's books."""
    params = ReviewListParams(
        cursor=cursor,
        limit=limit,
        source=source,
        min_rating=min_rating,
        max_rating=max_rating,
        sentiment=sentiment,
        is_competitor=is_competitor,
        book_id=book_id,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    reviews, next_cursor, total_count = await list_reviews(db, current_user["org_id"], params)
    return PaginatedResponse(
        items=[ReviewTriageRead.model_validate(r) for r in reviews],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        total_count=total_count,
    )


@router.get(
    "/book/{book_id}",
    response_model=PaginatedResponse[ReviewTriageRead],
    summary="Get book reviews",
    description="Get reviews for a specific book with sentiment analysis and filters.",
)
async def get_book_reviews_endpoint(
    book_id: UUID,
    cursor: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    sentiment: SentimentLabel | None = Query(None),
    min_rating: float | None = Query(None, ge=0.0, le=5.0),
    max_rating: float | None = Query(None, ge=0.0, le=5.0),
    sort_by: str = Query("review_date"),
    sort_dir: str = Query("desc"),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get reviews for a specific book with sentiment analysis."""
    params = ReviewListParams(
        cursor=cursor,
        limit=limit,
        sentiment=sentiment,
        min_rating=min_rating,
        max_rating=max_rating,
        sort_by=sort_by,
        sort_dir=sort_dir,
    )
    reviews, next_cursor, total_count = await get_reviews_for_book(db, current_user["org_id"], book_id, params)
    return PaginatedResponse(
        items=[ReviewTriageRead.model_validate(r) for r in reviews],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        total_count=total_count,
    )


@router.get(
    "/sentiment/{book_id}",
    response_model=SentimentBreakdown,
    summary="Get sentiment breakdown",
    description="Get sentiment breakdown (positive/neutral/negative) and key themes for a book.",
)
async def get_sentiment_endpoint(
    book_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get sentiment breakdown for a book (positive/neutral/negative, key themes)."""
    return await get_sentiment_breakdown(db, current_user["org_id"], book_id)


@router.get(
    "/velocity/{book_id}",
    response_model=VelocityReport,
    summary="Get review velocity",
    description="Get review velocity (rate of new reviews) over time for a book.",
)
async def get_velocity_endpoint(
    book_id: UUID,
    period: VelocityPeriod = Query(VelocityPeriod.WEEKLY),
    lookback: int | None = Query(None, ge=1, le=52),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get review velocity over time for a book."""
    return await compute_velocity_from_snapshots(db, current_user["org_id"], book_id, period, lookback)


@router.get(
    "/alerts",
    response_model=PaginatedResponse[ReviewAlertRead],
    summary="List review alerts",
    description="List active review alerts such as negative reviews, velocity drops, and competitor surges.",
)
async def list_alerts_endpoint(
    cursor: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    alert_type: AlertType | None = Query(None),
    severity: AlertSeverity | None = Query(None),
    is_acknowledged: bool | None = Query(False),
    book_id: UUID | None = Query(None),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """List active review alerts (negative review, velocity drop, competitor surge)."""
    params = AlertListParams(
        cursor=cursor,
        limit=limit,
        alert_type=alert_type,
        severity=severity,
        is_acknowledged=is_acknowledged,
        book_id=book_id,
    )
    alerts, next_cursor, total_count = await list_alerts(db, current_user["org_id"], params)
    return PaginatedResponse(
        items=[ReviewAlertRead.model_validate(a) for a in alerts],
        next_cursor=next_cursor,
        has_more=next_cursor is not None,
        total_count=total_count,
    )


@router.patch(
    "/alerts/{alert_id}/acknowledge",
    response_model=ReviewAlertRead,
    summary="Acknowledge review alert",
    description="Acknowledge a review alert to dismiss it from the active list.",
)
async def acknowledge_alert_endpoint(
    alert_id: UUID,
    body: AlertAcknowledgeRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Acknowledge an alert."""
    alert = await acknowledge_alert(db, current_user["org_id"], alert_id, current_user["user_id"])
    if not alert:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Alert not found",
        )
    return ReviewAlertRead.model_validate(alert)


@router.post(
    "/analyze",
    response_model=BatchAnalysisResponse,
    summary="Batch analyze reviews",
    description="AI-analyze a batch of reviews to extract themes, complaints, and praise.",
)
async def analyze_reviews_endpoint(
    body: BatchAnalysisRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """AI analyze a batch of reviews (themes, complaints, praise)."""
    return await analyze_reviews_batch(db, current_user["org_id"], body)


@router.get(
    "/reputation/{book_id}",
    response_model=ReputationHealthMetrics,
    summary="Get reputation score",
    description="Get reputation score and health metrics for a book based on review data.",
)
async def get_reputation_endpoint(
    book_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get reputation score and health metrics for a book."""
    return await compute_reputation_score(db, current_user["org_id"], book_id)


@router.post(
    "/acquisition/tips",
    response_model=AcquisitionTipsResponse,
    summary="Get review acquisition tips",
    description="Get AI-generated tips for improving review acquisition rate.",
)
async def get_acquisition_tips_endpoint(
    body: AcquisitionTipsRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get AI-generated tips for improving review acquisition."""
    return await generate_acquisition_tips(body)


# --- P-07: ingestion, computed views, LLM features, rules, ARC, widgets ---
#
# Reviews enter only through POST "" and POST /import: there is no store API
# or scraper behind this module. Every view below is computed from the
# stored rows; LLM features answer 503 when no provider key is configured.


def _triage(review) -> ReviewTriageRead:
    return ReviewTriageRead.model_validate(review)


@router.post(
    "",
    response_model=ReviewTriageRead,
    status_code=status.HTTP_201_CREATED,
    summary="Add a review",
    description="Store one review entered by hand (there is no store API behind this module).",
)
async def create_review_endpoint(
    body: ReviewCreate,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return _triage(await manage.create_review(db, current_user["org_id"], body))


@router.post(
    "/import",
    response_model=ReviewImportResult,
    summary="Import reviews from CSV",
    description="Import pasted CSV (header row; 'rating' required). Duplicate source_review_ids are skipped.",
)
async def import_reviews_endpoint(
    body: ReviewImportRequest,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await manage.import_reviews(db, current_user["org_id"], body)


@router.get("/stats", response_model=ReviewStats, summary="Review statistics")
async def get_review_stats(
    book_id: UUID | None = Query(None),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Aggregate statistics over the org's stored (non-competitor) reviews."""
    return await intelligence.compute_stats(db, current_user["org_id"], book_id)


@router.get("/sentiment-trend", response_model=SentimentTrendResponse, summary="Monthly sentiment trend")
async def get_sentiment_trend(
    book_id: UUID | None = Query(None),
    period: str = Query("6m", pattern="^(3m|6m|12m|all)$"),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Monthly review count, average rating and sentiment score (analysed reviews only)."""
    return await intelligence.compute_sentiment_trend(db, current_user["org_id"], book_id, period)


@router.get("/insights", response_model=ReviewInsightsResponse, summary="Review insights")
async def get_review_insights(
    book_id: UUID | None = Query(None),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Themes, keywords, weekly counts and action items computed from stored reviews."""
    return await intelligence.compute_insights(db, current_user["org_id"], book_id)


@router.post("/insights/summary", response_model=InsightSummaryResponse, summary="AI summary of reviews")
async def summarize_reviews_endpoint(
    body: InsightSummaryRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """LLM summary of the most recent reviews. 503 when no LLM provider is configured."""
    return await generation.summarize_reviews(db, current_user["org_id"], body)


@router.get("/book-summaries", response_model=list[BookReviewSummary], summary="Per-book review summaries")
async def get_book_review_summaries(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """One summary per book that has stored reviews."""
    return await intelligence.compute_book_summaries(db, current_user["org_id"])


@router.post("/optimize-back-matter", response_model=BackMatterResponse, summary="Rewrite back-matter review request")
async def optimize_back_matter(
    body: BackMatterRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """LLM score + rewrite of the end-of-book review request. 503 when no LLM provider is configured."""
    return await generation.optimize_back_matter(db, current_user["org_id"], body)


@router.post("/email-sequences/generate", response_model=EmailSequenceResponse, summary="Generate review emails")
async def generate_email_sequence(
    body: EmailSequenceRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """LLM-written review-request email sequence. 503 when no LLM provider is configured."""
    return await generation.generate_email_sequence(db, current_user["org_id"], body)


@router.get("/arc-campaigns", response_model=list[ARCCampaignView], summary="List ARC campaigns")
async def list_arc_campaigns(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The org's ARC campaigns (shared with the marketing module's arc_campaigns table)."""
    return await manage.list_arc_campaigns(db, current_user["org_id"])


@router.post(
    "/arc-campaigns",
    response_model=ARCCampaignView,
    status_code=status.HTTP_201_CREATED,
    summary="Create ARC campaign",
)
async def create_arc_campaign(
    body: ARCCampaignCreateRequest,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Create a draft ARC campaign for one of the org's books."""
    return await manage.create_arc_campaign(db, current_user["org_id"], current_user["user_id"], body)


@router.get("/alerts/history", response_model=list[AlertNotification], summary="Fired alerts")
async def get_alert_history(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """The 50 most recent alerts the checker raised for the org (acknowledged or not)."""
    return await manage.alert_history(db, current_user["org_id"])


@router.get("/alerts/rules", response_model=list[AlertRuleRead], summary="List alert rules")
async def list_alert_rules(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await manage.list_rules(db, current_user["org_id"])


@router.post(
    "/alerts/rules",
    response_model=AlertRuleRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create alert rule",
)
async def create_alert_rule(
    body: AlertRuleCreate,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Configure which alert checks run (and with what thresholds) for the org or one book."""
    return await manage.create_rule(db, current_user["org_id"], current_user["user_id"], body)


@router.patch("/alerts/rules/{rule_id}", response_model=AlertRuleRead, summary="Update alert rule")
async def update_alert_rule(
    rule_id: UUID,
    body: AlertRuleUpdate,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await manage.update_rule(db, current_user["org_id"], rule_id, body)


@router.delete("/alerts/rules/{rule_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete alert rule")
async def delete_alert_rule(
    rule_id: UUID,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await manage.delete_rule(db, current_user["org_id"], rule_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Embeddable widget, author side (the public surface is reviews_public) ---


async def record_audit(db: AsyncSession, **kwargs) -> None:
    # Imported on use: importing app.core.audit at module import time pulls
    # in the model barrel and closes an import cycle through agent_system
    # whenever this package is the first thing imported (e.g. a Celery task).
    from app.core.audit import record_audit as _record_audit

    await _record_audit(db, **kwargs)


async def _widget_read(db: AsyncSession, org_id: UUID, widget) -> WidgetRead:
    from sqlalchemy import func, select

    from app.modules.review_intelligence.models import BookReview

    titles = await book_titles(db, org_id, [widget.book_id])
    published = (
        await db.execute(
            select(func.count(BookReview.id)).where(
                BookReview.org_id == org_id,
                BookReview.book_id == widget.book_id,
                BookReview.widget_published.is_(True),
                BookReview.is_competitor.is_(False),
                BookReview.deleted_at.is_(None),
            )
        )
    ).scalar() or 0
    base = f"{get_settings().API_V1_PREFIX}/public/reviews/widgets/{widget.public_token}"
    return WidgetRead(
        id=widget.id,
        book_id=widget.book_id,
        book_title=titles.get(widget.book_id),
        public_token=widget.public_token,
        enabled=widget.enabled,
        title=widget.title,
        max_reviews=widget.max_reviews,
        show_reviewer_name=widget.show_reviewer_name,
        published_review_count=int(published),
        script_path=f"{base}.js",
        data_path=base,
        created_at=widget.created_at,
    )


@router.get("/widgets", response_model=list[WidgetRead], summary="List review widgets")
async def list_widgets_endpoint(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    org_id = current_user["org_id"]
    return [await _widget_read(db, org_id, w) for w in await widget_service.list_widgets(db, org_id)]


@router.post(
    "/widgets",
    response_model=WidgetRead,
    status_code=status.HTTP_201_CREATED,
    summary="Create a review widget",
    description="Opt a book in to the public embeddable widget. Only reviews published to the widget are shown.",
)
async def create_widget_endpoint(
    body: WidgetCreate,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    org_id = current_user["org_id"]
    widget = await widget_service.create_widget(
        db,
        org_id,
        current_user["user_id"],
        book_id=body.book_id,
        title=body.title,
        max_reviews=body.max_reviews,
        show_reviewer_name=body.show_reviewer_name,
        enabled=body.enabled,
    )
    await record_audit(
        db,
        actor_user_id=current_user["user_id"],
        org_id=org_id,
        action="reviews.widget.create",
        target_type="review_widget",
        target_id=widget.id,
        metadata={"book_id": str(widget.book_id), "enabled": widget.enabled},
    )
    return await _widget_read(db, org_id, widget)


@router.patch("/widgets/{widget_id}", response_model=WidgetRead, summary="Update a review widget")
async def update_widget_endpoint(
    widget_id: UUID,
    body: WidgetUpdate,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    org_id = current_user["org_id"]
    changes = body.model_dump(exclude_unset=True, exclude={"rotate_token"})
    widget = await widget_service.update_widget(db, org_id, widget_id, changes, rotate_token=body.rotate_token)
    await record_audit(
        db,
        actor_user_id=current_user["user_id"],
        org_id=org_id,
        action="reviews.widget.update",
        target_type="review_widget",
        target_id=widget.id,
        metadata={"changes": sorted(changes), "rotated_token": body.rotate_token},
    )
    return await _widget_read(db, org_id, widget)


@router.delete("/widgets/{widget_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a review widget")
async def delete_widget_endpoint(
    widget_id: UUID,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    org_id = current_user["org_id"]
    await widget_service.delete_widget(db, org_id, widget_id)
    await record_audit(
        db,
        actor_user_id=current_user["user_id"],
        org_id=org_id,
        action="reviews.widget.delete",
        target_type="review_widget",
        target_id=widget_id,
    )
    return Response(status_code=status.HTTP_204_NO_CONTENT)


# --- Single-review triage. Keep last: "/{review_id}" would shadow nothing
# today, but a later GET "/{review_id}" must not swallow the routes above. ---


@router.patch("/{review_id}", response_model=ReviewTriageRead, summary="Update review triage")
async def update_review(
    review_id: UUID,
    body: ReviewUpdate,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Mark read, flag, or publish a review to the book's widget."""
    return _triage(await manage.update_review(db, current_user["org_id"], review_id, body))


@router.delete("/{review_id}", status_code=status.HTTP_204_NO_CONTENT, summary="Delete a review")
async def delete_review(
    review_id: UUID,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
) -> Response:
    await manage.delete_review(db, current_user["org_id"], review_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)
