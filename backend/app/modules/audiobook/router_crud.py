"""FastAPI router for audiobook project CRUD endpoints (/api/v1/audiobooks/...)."""

from __future__ import annotations

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.database import get_db
from app.modules.audiobook import service_crud
from app.modules.audiobook.schemas_extended import (
    CostEstimateResponse,
    ProjectCreateRequest,
    ProjectDetailResponse,
    ProjectListResponse,
    ProjectPauseResponse,
    ProjectResponse,
    ProjectResumeResponse,
    ProjectUpdateRequest,
    WizardCreateRequest,
)

router = APIRouter()


# ── Project CRUD endpoints ────────────────────────────────────────────────


@router.post(
    "/",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create audiobook project",
    description="Create a new audiobook project from a book.",
)
async def create_project(
    body: ProjectCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await service_crud.create_project(db, current_user["org_id"], body.model_dump())
    except ValueError as e:
        # The book is missing or belongs to another org: same answer for both.
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Book not found.") from e


@router.get(
    "/",
    response_model=ProjectListResponse,
    summary="List audiobook projects",
    description="List audiobook projects for the organization with pagination and optional status filter.",
)
async def list_projects(
    page: int = Query(1, ge=1),
    per_page: int = Query(20, ge=1, le=100),
    status_filter: str | None = Query(None, alias="status"),
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await service_crud.list_projects(db, current_user["org_id"], page, per_page, status_filter)


@router.get(
    "/{project_id}",
    response_model=ProjectDetailResponse,
    summary="Get audiobook project",
    description="Get an audiobook project with its chapters.",
)
async def get_project(
    project_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await service_crud.get_project(db, project_id, current_user["org_id"])
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )
    return result


@router.patch(
    "/{project_id}",
    response_model=ProjectResponse,
    summary="Update audiobook project",
    description="Update settings for an audiobook project.",
)
async def update_project(
    project_id: UUID,
    body: ProjectUpdateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await service_crud.update_project(
        db, project_id, current_user["org_id"], body.model_dump(exclude_unset=True)
    )
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )
    return result


@router.delete(
    "/{project_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete audiobook project",
    description="Soft-delete an audiobook project.",
)
async def delete_project(
    project_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    deleted = await service_crud.delete_project(db, project_id, current_user["org_id"])
    if not deleted:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )


# ── Creation Wizard endpoint ──────────────────────────────────────────────


@router.post(
    "/create-from-wizard",
    response_model=ProjectResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create audiobook project from wizard",
    description="Create a new audiobook project from manuscript via creation wizard with tier, voice, platform, and budget settings.",
)
async def create_project_from_wizard(
    body: WizardCreateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    try:
        return await service_crud.create_project_from_wizard(db, current_user["org_id"], body.model_dump())
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Manuscript not found.") from e


# ── Pause/Resume endpoints ────────────────────────────────────────────────


@router.patch(
    "/{project_id}/pause",
    response_model=ProjectPauseResponse,
    summary="Pause audiobook generation",
    description="Pause an audiobook project's generation process.",
)
async def pause_project(
    project_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await service_crud.pause_project(db, project_id, current_user["org_id"])
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )
    return result


@router.patch(
    "/{project_id}/resume",
    response_model=ProjectResumeResponse,
    summary="Resume audiobook generation",
    description="Resume a paused audiobook project's generation process.",
)
async def resume_project(
    project_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await service_crud.resume_project(db, project_id, current_user["org_id"])
    if not result:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )
    return result


# ── Cost estimate ─────────────────────────────────────────────────────────


@router.get(
    "/{project_id}/cost-estimate",
    response_model=CostEstimateResponse,
    summary="Estimate audiobook generation cost",
    description=(
        "Estimate narration length and TTS cost from the project's chapter word "
        "counts and the narrator voice's per-minute price. When the voice has no "
        "price, the cost is null and the response says why."
    ),
)
async def get_cost_estimate(
    project_id: UUID,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    result = await service_crud.estimate_project_cost(db, project_id, current_user["org_id"])
    if result is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Project not found.",
        )
    return result
