"""FastAPI router for the Cover Design Studio.

Route order matters: Starlette matches in declaration order, so every static
path (``/templates``, ``/competitor-analysis``, ``/ab-tests``, ``/book/...``)
is declared before the ``/{cover_id}`` routes. When ``GET /{cover_id}`` came
first it captured ``/competitor-analysis`` and ``/ab-tests`` and answered 422.
``tests/integration/test_p14_cover_design.py`` pins the order.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Path, Query, Request, status
from fastapi.responses import Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.contracts import SuccessResponse
from app.core.dependencies import get_current_user
from app.core.tenant import tenant_bypass
from app.database import get_db
from app.modules.cover_design import service
from app.modules.cover_design.schemas import (
    ABTestResponse,
    ABTestResultsResponse,
    CompetitorAnalysisResponse,
    CompetitorCoverAnalysisRequest,
    CoverGenerateRequest,
    CoverGenre,
    CoverResponse,
    CoverTemplateResponse,
    CoverUpdateRequest,
    CoverVariationRequest,
    CreateABTestRequest,
    DuplicateCoverRequest,
    EndABTestRequest,
    ExportRequest,
    PublicABTestResponse,
    PublicVoteRequest,
    SetActiveCoverRequest,
    UpdateEditorStateRequest,
    VoteRequest,
    VoteResponse,
)

router = APIRouter(prefix="/covers", tags=["covers"])


# ---------------------------------------------------------------------------
# Static paths first
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=SuccessResponse[list[CoverResponse]],
    summary="List covers with optional filters",
)
async def list_covers_filtered(
    project_id: UUID | None = Query(None),
    format: str | None = Query(None),
    sort: str = Query("created_at"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    covers = await service.list_covers(
        db,
        current_user["org_id"],
        project_id=project_id,
        format_filter=format,
        sort_by=sort,
    )
    return SuccessResponse(data=covers)


@router.post(
    "/generate",
    response_model=SuccessResponse[CoverResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Generate a cover concept via AI",
    description="Generate an AI cover concept based on genre, title, and style preferences.",
)
async def generate_cover(
    request: CoverGenerateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    cover = await service.generate_cover(db, current_user["org_id"], request)
    return SuccessResponse(data=cover)


@router.get(
    "/templates",
    response_model=SuccessResponse[list[CoverTemplateResponse]],
    summary="List cover templates, optionally filtered by genre",
    description="List available cover design templates with optional genre filter.",
)
async def list_templates(
    genre: CoverGenre | None = Query(None, description="Filter templates by genre"),
):
    templates = await service.list_templates(genre)
    return SuccessResponse(data=templates)


@router.get(
    "/templates/{template_id}",
    response_model=SuccessResponse[CoverTemplateResponse],
    summary="Get template by ID",
)
async def get_template_by_id(
    template_id: str,
):
    templates = await service.list_templates()
    template = next((t for t in templates if t.id == template_id), None)
    if not template:
        raise HTTPException(status_code=404, detail=f"Template {template_id} not found")
    return SuccessResponse(data=template)


@router.post(
    "/analyze-competitors",
    response_model=SuccessResponse[CompetitorAnalysisResponse],
    summary="Analyse competitor covers in a niche",
    description=(
        "Colour, brightness and mood analysis of competitor cover images the caller supplies. "
        "Typography, layout and imagery style need a vision model and are returned as null."
    ),
)
async def analyze_competitors(
    request: CompetitorCoverAnalysisRequest,
    current_user: dict = Depends(get_current_user),
):
    analysis = await service.analyze_competitors(request)
    return SuccessResponse(data=analysis)


@router.get(
    "/competitor-analysis",
    response_model=SuccessResponse[CompetitorAnalysisResponse],
    summary="Get competitor analysis",
)
async def get_competitor_analysis(
    genre: CoverGenre = Query(...),
    subcategory: str | None = Query(None, max_length=200),
    current_user: dict = Depends(get_current_user),
):
    niche_keywords = [subcategory] if subcategory else [genre.value]
    request = CompetitorCoverAnalysisRequest(
        genre=genre,
        niche_keywords=niche_keywords,
        max_results=10,
    )
    analysis = await service.analyze_competitors(request)
    return SuccessResponse(data=analysis)


@router.get(
    "/book/{book_id}",
    response_model=SuccessResponse[list[CoverResponse]],
    summary="List covers for a specific book",
    description="List all cover designs associated with a specific book.",
)
async def list_covers_for_book(
    book_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    covers = await service.list_covers_for_book(db, current_user["org_id"], book_id)
    return SuccessResponse(data=covers)


@router.post(
    "/book/{book_id}/active",
    response_model=SuccessResponse[CoverResponse],
    summary="Make one cover the book's active cover",
)
async def set_active_cover(
    book_id: UUID,
    request: SetActiveCoverRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    cover = await service.set_active_cover(db, current_user["org_id"], book_id, request.cover_id)
    return SuccessResponse(data=cover)


# ---------------------------------------------------------------------------
# A/B tests (static /ab-tests paths, still before /{cover_id})
# ---------------------------------------------------------------------------


@router.post(
    "/ab-tests",
    response_model=SuccessResponse[ABTestResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Create A/B test",
)
async def create_ab_test_endpoint(
    request: CreateABTestRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    ab_test = await service.create_ab_test(db, current_user["org_id"], name=request.name, cover_ids=request.cover_ids)
    return SuccessResponse(data=ab_test)


@router.get(
    "/ab-tests",
    response_model=SuccessResponse[list[ABTestResponse]],
    summary="List A/B tests",
)
async def list_ab_tests_endpoint(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    tests = await service.list_ab_tests(db, current_user["org_id"])
    return SuccessResponse(data=tests)


@router.get(
    "/ab-tests/{test_id}",
    response_model=SuccessResponse[ABTestResultsResponse],
    summary="Get A/B test results",
)
async def get_ab_test_endpoint(
    test_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    test = await service.get_ab_test(db, test_id, current_user["org_id"])
    return SuccessResponse(data=test)


@router.post(
    "/ab-tests/{test_id}/vote",
    response_model=SuccessResponse[VoteResponse],
    summary="Vote on A/B test (PUBLIC)",
)
async def vote_on_ab_test_endpoint(
    test_id: UUID,
    request: VoteRequest,
    http_request: Request,
    db: AsyncSession = Depends(get_db),
):
    """Public endpoint - no authentication required."""
    client_ip = http_request.client.host if http_request.client else None
    # No caller org exists here: the (unguessable) test id is the capability.
    with tenant_bypass("covers: public A/B vote resolves the test by its id"):
        result = await service.vote_on_ab_test(
            db,
            test_id,
            choice=request.choice,
            voter_fingerprint=request.voter_fingerprint,
            cover_id=request.cover_id,
            client_ip=client_ip,
        )
    return SuccessResponse(data=result)


@router.patch(
    "/ab-tests/{test_id}/end",
    response_model=SuccessResponse[ABTestResponse],
    summary="End A/B test",
)
async def end_ab_test_endpoint(
    test_id: UUID,
    request: EndABTestRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    test = await service.end_ab_test(db, current_user["org_id"], test_id, winner_cover_id=request.winner_cover_id)
    return SuccessResponse(data=test)


# ---------------------------------------------------------------------------
# Public vote page (frontend /vote/{token}): no auth, addressed by share token
# ---------------------------------------------------------------------------


@router.get(
    "/vote/{share_token}",
    response_model=SuccessResponse[PublicABTestResponse],
    summary="Public: the A/B test behind a share link",
)
async def get_public_ab_test_endpoint(
    share_token: str = Path(..., min_length=8, max_length=100),
    db: AsyncSession = Depends(get_db),
):
    # No caller org: the unguessable share token is the capability.
    with tenant_bypass("covers: public A/B vote page resolves the test by its share token"):
        test = await service.get_public_ab_test(db, share_token)
    return SuccessResponse(data=test)


@router.post(
    "/vote/{share_token}",
    response_model=SuccessResponse[VoteResponse],
    summary="Public: vote through a share link (one vote per voter fingerprint)",
)
async def vote_by_token_endpoint(
    request: PublicVoteRequest,
    http_request: Request,
    share_token: str = Path(..., min_length=8, max_length=100),
    db: AsyncSession = Depends(get_db),
):
    client_ip = http_request.client.host if http_request.client else None
    with tenant_bypass("covers: public A/B vote resolves the test by its share token"):
        result = await service.vote_by_token(
            db,
            share_token,
            cover_id=request.cover_id,
            voter_fingerprint=request.voter_fingerprint,
            client_ip=client_ip,
        )
    return SuccessResponse(data=result)


# ---------------------------------------------------------------------------
# /{cover_id} routes: keep these LAST
# ---------------------------------------------------------------------------


@router.get(
    "/{cover_id}",
    response_model=SuccessResponse[CoverResponse],
    summary="Get a single cover by ID",
)
async def get_cover_by_id(
    cover_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    cover = await service.get_cover_by_id(db, current_user["org_id"], cover_id)
    return SuccessResponse(data=cover)


@router.patch(
    "/{cover_id}",
    response_model=SuccessResponse[CoverResponse],
    summary="Update cover metadata (title, subtitle, author, genre)",
)
async def update_cover_metadata(
    cover_id: UUID,
    updates: CoverUpdateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    cover = await service.update_cover(
        db, current_user["org_id"], cover_id, **updates.model_dump(exclude_unset=True, mode="json")
    )
    return SuccessResponse(data=cover)


@router.delete(
    "/{cover_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete a cover (soft-delete)",
    description="Soft-delete a cover design. The record is retained but hidden from listings.",
)
async def delete_cover(
    cover_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    deleted = await service.delete_cover(db, current_user["org_id"], cover_id)
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail=f"Cover {cover_id} not found",
        )
    return


@router.post(
    "/{cover_id}/variations",
    response_model=SuccessResponse[list[CoverResponse]],
    status_code=status.HTTP_201_CREATED,
    summary="Generate variations of an existing cover",
    description="Generate style or color variations of an existing cover design.",
)
async def create_variations(
    cover_id: UUID,
    request: CoverVariationRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    try:
        variations = await service.create_variations(db, current_user["org_id"], cover_id, request)
    except ValueError as exc:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail=str(exc)) from exc
    return SuccessResponse(data=variations)


@router.post(
    "/{cover_id}/duplicate",
    response_model=SuccessResponse[CoverResponse],
    status_code=status.HTTP_201_CREATED,
    summary="Duplicate a cover",
)
async def duplicate_cover(
    cover_id: UUID,
    request: DuplicateCoverRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    cover = await service.duplicate_cover(
        db, current_user["org_id"], cover_id, title=request.title, author_name=request.author_name
    )
    return SuccessResponse(data=cover)


@router.patch(
    "/{cover_id}/editor-state",
    response_model=SuccessResponse[CoverResponse],
    summary="Save editor state",
)
async def update_editor_state(
    cover_id: UUID,
    request: UpdateEditorStateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    cover = await service.update_editor_state(
        db,
        current_user["org_id"],
        cover_id,
        request.editor_state.model_dump(),
    )
    return SuccessResponse(data=cover)


@router.post(
    "/{cover_id}/export",
    summary="Export cover as a file (png, jpg or pdf)",
    response_class=Response,
    responses={200: {"content": {"image/png": {}, "image/jpeg": {}, "application/pdf": {}}}},
)
async def export_cover_endpoint(
    cover_id: UUID,
    request: ExportRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    data, filename, content_type = await service.export_cover(
        db,
        current_user["org_id"],
        cover_id,
        export_format=request.format.value,
        dpi=request.dpi,
        include_bleed=request.include_bleed,
        color_profile=request.color_profile,
    )
    return Response(
        content=data,
        media_type=content_type,
        headers={"Content-Disposition": f'attachment; filename="{filename}"'},
    )
