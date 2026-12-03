"""FastAPI router for the Competitor Weakness Finder module.

Endpoints:
  POST /competitors/analyze          - Deep analyze a competitor book
  GET  /competitors/{id}/weaknesses  - Get detected weaknesses
  POST /competitors/batch-analyze    - Analyze top N books in a category
  GET  /competitors/{id}/opportunity  - Get opportunity blueprint
  POST /competitors/gap-analysis     - Cover/title/content gap analysis
  GET  /competitors/alerts           - Get competitor alerts

Tracked competitors and read-backs (P-18; every answer comes from stored rows
of the caller's organisation, see tracking.py):
  POST   /competitors                       - Track a competitor (ASIN / URL / title)
  GET    /competitors                       - List tracked competitors
  DELETE /competitors/{id}                  - Stop tracking
  GET    /competitors/{id}/bsr-history      - Stored BSR points
  GET    /competitors/{id}/reviews          - Stored reviews
  POST   /competitors/compare               - Side by side (+ optional LLM strategy, 503 without a key)
  GET    /competitors/analyses              - Stored analyses
  GET    /competitors/analyses/{id}         - One analysis with weaknesses, blueprint, book
  GET    /competitors/gap-analysis/{id}     - One stored gap analysis
  PATCH  /competitors/alerts/{id}           - Mark read / dismissed
  DELETE /competitors/alerts/{id}           - Delete an alert
  GET    /competitors/alerts/history        - All stored alerts, newest first

Removed: POST /competitors/alerts. It echoed the body back as an "alert
rule", but nothing evaluates custom rules (alerts come from the fixed
thresholds in tasks/competitor_finder.check_competitor_alerts), so a created
rule could never fire.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.competitor_finder import tracking
from app.modules.competitor_finder.schemas import (
    AddCompetitorRequest,
    AlertHistoryResponse,
    AlertUpdateRequest,
    BatchAnalyzeRequest,
    BatchAnalyzeResponse,
    BsrHistoryResponse,
    CompareRequest,
    ComparisonResult,
    CompetitorAlertSchema,
    CompetitorAnalysisDetail,
    CompetitorAnalysisSchema,
    CompetitorAnalyzeRequest,
    CompetitorReviewsResponse,
    GapAnalysisRequest,
    GapAnalysisSchema,
    OpportunityBlueprintSchema,
    TrackedCompetitor,
    TrackedCompetitorList,
    WeaknessSignalSchema,
)
from app.modules.competitor_finder.service import CompetitorFinderService
from app.tasks.competitor_finder import process_batch_analysis, process_single_analysis

# D-3 role vocabulary: viewers read, these roles change tracked data.
WRITE_ROLES = ("owner", "admin", "editor", "writer")

VALID_MARKETPLACES = {"US", "UK", "DE", "FR", "JP", "IT", "ES", "IN", "CA", "AU"}

router = APIRouter()


@router.post(
    "/analyze",
    response_model=CompetitorAnalysisSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Deep analyze a competitor book",
    description="Analyze reviews, listing, and positioning of a competitor book.",
)
async def analyze_competitor(
    request: CompetitorAnalyzeRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = CompetitorFinderService(db)
    try:
        analysis = await service.analyze_competitor(
            request=request,
            org_id=current_user["org_id"],
        )
        process_single_analysis.delay(
            analysis_id=str(analysis.id),
            org_id=str(current_user["org_id"]),
            include_opportunity=request.include_opportunity,
        )
        return analysis
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.get(
    "/{analysis_id}/weaknesses",
    response_model=list[WeaknessSignalSchema],
    summary="Get detected weaknesses from analysis",
    description="Returns all weakness signals detected during review analysis.",
)
async def get_weaknesses(
    analysis_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = CompetitorFinderService(db)
    try:
        return await service.get_weaknesses(
            analysis_id=analysis_id,
            org_id=current_user["org_id"],
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.post(
    "/batch-analyze",
    response_model=BatchAnalyzeResponse,
    status_code=status.HTTP_202_ACCEPTED,
    summary="Batch analyze top N books in a category",
    description="Starts analysis for the top N competitor books in a given category.",
)
async def batch_analyze(
    request: BatchAnalyzeRequest,
    marketplace: str = Query("US", description="Amazon marketplace code"),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if marketplace not in VALID_MARKETPLACES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid marketplace '{marketplace}'. Must be one of: {', '.join(sorted(VALID_MARKETPLACES))}",
        )
    service = CompetitorFinderService(db)
    try:
        analyses = await service.batch_analyze(
            request=request,
            org_id=current_user["org_id"],
        )
        task = process_batch_analysis.delay(
            analysis_ids=[str(a.id) for a in analyses],
            org_id=str(current_user["org_id"]),
            include_opportunity=request.include_opportunity,
        )
        return BatchAnalyzeResponse(
            task_id=task.id,
            analyses_created=len(analyses),
            book_ids=[a.book_id for a in analyses],
            message=f"Batch analysis started for {len(analyses)} books",
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.get(
    "/{analysis_id}/opportunity",
    response_model=OpportunityBlueprintSchema | None,
    summary="Get opportunity blueprint",
    description="Returns the AI-generated opportunity blueprint for beating this competitor.",
)
async def get_opportunity(
    analysis_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = CompetitorFinderService(db)
    try:
        opportunity = await service.get_opportunity(
            analysis_id=analysis_id,
            org_id=current_user["org_id"],
        )
        if not opportunity:
            raise HTTPException(
                status_code=status.HTTP_404_NOT_FOUND,
                detail="No opportunity blueprint found for this analysis",
            )
        return opportunity
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.post(
    "/gap-analysis",
    response_model=GapAnalysisSchema,
    status_code=status.HTTP_201_CREATED,
    summary="Run gap analysis for a niche",
    description="Analyze cover, title, and content gaps across competitor books in a niche.",
)
async def gap_analysis(
    request: GapAnalysisRequest,
    marketplace: str = Query("US", description="Amazon marketplace code"),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if marketplace not in VALID_MARKETPLACES:
        raise HTTPException(
            status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
            detail=f"Invalid marketplace '{marketplace}'. Must be one of: {', '.join(sorted(VALID_MARKETPLACES))}",
        )
    service = CompetitorFinderService(db)
    try:
        return await service.run_gap_analysis(
            request=request,
            org_id=current_user["org_id"],
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(e)) from e


@router.get(
    "/alerts",
    response_model=list[CompetitorAlertSchema],
    summary="Get competitor alerts",
    description="Get alerts for price changes, new books, BSR shifts, and review spikes.",
)
async def get_alerts(
    include_dismissed: bool = Query(False, description="Include dismissed alerts"),
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    service = CompetitorFinderService(db)
    return await service.get_alerts(
        org_id=current_user["org_id"],
        include_dismissed=include_dismissed,
        limit=limit,
    )


# ------------------------------------------------------------------
# Tracked competitors (P-18)
# ------------------------------------------------------------------


@router.post("", status_code=201, response_model=TrackedCompetitor, summary="Track a competitor")
async def add_competitor(
    body: AddCompetitorRequest,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Track a competitor by ASIN, Amazon URL or title.

    The book is looked up through market_intelligence. Without live market
    data an ASIN/URL is still tracked, but only the identifier (and an
    optional ``title`` from the request) is stored, with
    ``data_source: "unavailable"``; a title search answers 503.
    """
    return await tracking.add_competitor(db, current_user["org_id"], body)


@router.get("", response_model=TrackedCompetitorList, summary="List tracked competitors")
async def list_tracked(
    project_id: str | None = Query(None, max_length=64),
    sort: str = Query("bsr"),
    order: str = Query("asc", pattern="^(asc|desc)$"),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if sort not in tracking.SORT_FIELDS:
        raise HTTPException(status_code=422, detail=f"sort must be one of: {', '.join(sorted(tracking.SORT_FIELDS))}")
    return await tracking.list_tracked(
        db, current_user["org_id"], project_id=project_id, sort=sort, order=order, page=page, limit=limit
    )


@router.get("/analyses", response_model=list[CompetitorAnalysisSchema], summary="List stored analyses")
async def list_analyses(
    limit: int = Query(50, ge=1, le=200),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await tracking.list_analyses(db, current_user["org_id"], limit)


@router.get(
    "/analyses/{analysis_id}",
    response_model=CompetitorAnalysisDetail,
    summary="One analysis with its weaknesses, blueprint and book",
)
async def get_analysis(
    analysis_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    found = await tracking.get_analysis_detail(db, current_user["org_id"], analysis_id)
    base = CompetitorAnalysisSchema.model_validate(found["analysis"]).model_dump()
    return CompetitorAnalysisDetail(
        **base,
        weaknesses=[WeaknessSignalSchema.model_validate(w) for w in found["weaknesses"]],
        opportunity=(OpportunityBlueprintSchema.model_validate(found["opportunity"]) if found["opportunity"] else None),
        book=found["book"],
    )


@router.get("/gap-analysis/{gap_id}", response_model=GapAnalysisSchema, summary="One stored gap analysis")
async def get_gap_analysis(
    gap_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await tracking.get_gap_analysis(db, current_user["org_id"], gap_id)


@router.delete("/{competitor_id}", summary="Stop tracking a competitor")
async def remove_competitor(
    competitor_id: UUID,
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    await tracking.remove_competitor(db, current_user["org_id"], competitor_id)
    return {"status": "removed", "id": str(competitor_id)}


@router.get("/{competitor_id}/bsr-history", response_model=BsrHistoryResponse, summary="Stored BSR history")
async def bsr_history(
    competitor_id: UUID,
    period: str = Query("90d", max_length=8),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await tracking.bsr_history(db, current_user["org_id"], competitor_id, period)


@router.get("/{competitor_id}/reviews", response_model=CompetitorReviewsResponse, summary="Stored reviews")
async def competitor_reviews(
    competitor_id: UUID,
    sort: str = Query("recent"),
    sentiment: str | None = Query(None),
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    if sort not in tracking.REVIEW_SORTS:
        raise HTTPException(status_code=422, detail=f"sort must be one of: {', '.join(sorted(tracking.REVIEW_SORTS))}")
    if sentiment is not None and sentiment not in tracking.REVIEW_SENTIMENTS:
        raise HTTPException(
            status_code=422,
            detail=f"sentiment must be one of: {', '.join(sorted(tracking.REVIEW_SENTIMENTS))}",
        )
    return await tracking.competitor_reviews(
        db, current_user["org_id"], competitor_id, sort=sort, sentiment=sentiment, page=page, limit=limit
    )


@router.post("/compare", response_model=ComparisonResult, summary="Compare tracked books side by side")
async def compare_books(
    body: CompareRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Stored figures and analysis weaknesses per book.

    ``generate_strategy: true`` also asks the LLM (llm_orchestration factory)
    for a positioning strategy built only from those stored facts; 503 when
    no provider is configured.
    """
    return await tracking.compare(db, current_user["org_id"], body)


# ------------------------------------------------------------------
# Alerts (P-18)
# ------------------------------------------------------------------


@router.get("/alerts/history", response_model=AlertHistoryResponse, summary="All stored alerts")
async def alert_history(
    page: int = Query(1, ge=1),
    limit: int = Query(20, ge=1, le=100),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await tracking.alert_history(db, current_user["org_id"], page, limit)


@router.patch("/alerts/{alert_id}", response_model=CompetitorAlertSchema, summary="Mark an alert read/dismissed")
async def update_alert(
    alert_id: UUID,
    body: AlertUpdateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await tracking.update_alert(db, current_user["org_id"], alert_id, body)


@router.delete("/alerts/{alert_id}", summary="Delete an alert")
async def delete_alert(
    alert_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    await tracking.delete_alert(db, current_user["org_id"], alert_id)
    return {"status": "deleted", "id": str(alert_id)}
