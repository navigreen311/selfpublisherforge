"""P-22 — per-user preferences, favorites and onboarding state.

Mounted by ``main.py`` at ``/api/v1/preferences`` with tag ``preferences`` (the
registration block there is frozen; add routes here only).

Every route acts on the *calling user's* own data, so any role may use them,
but only from an interactive session: preferences belong to a person, and an
API key has no person behind it.

    GET    /                       the caller's preferences (defaults if never saved)
    PATCH  /                       update theme / language / landing page / date format
    GET    /favorites              the caller's pinned items
    POST   /favorites              pin an item (idempotent; 201 new, 200 existing)
    GET    /favorites/lookup       is this item pinned? (for the pin toggle)
    DELETE /favorites/{favorite_id}
    GET    /onboarding             onboarding progress (resume point)
    PUT    /onboarding             save onboarding progress
"""

import uuid
from typing import Literal

from fastapi import APIRouter, Depends, Query, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_session_user
from app.database import get_db
from app.modules.preferences import service
from app.modules.preferences.schemas import (
    FavoriteCreate,
    FavoriteLookupOut,
    FavoriteOut,
    OnboardingOut,
    OnboardingUpdate,
    PreferencesOut,
    PreferencesUpdate,
)

router = APIRouter()


@router.get("", response_model=PreferencesOut)
async def get_preferences(
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    return await service.get_preferences(db, user_id=current_user["user_id"])


@router.patch("", response_model=PreferencesOut)
async def update_preferences(
    body: PreferencesUpdate,
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    return await service.update_preferences(
        db,
        org_id=current_user["org_id"],
        user_id=current_user["user_id"],
        changes=body.model_dump(exclude_unset=True),
    )


@router.get("/favorites", response_model=list[FavoriteOut])
async def list_favorites(
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_favorites(db, user_id=current_user["user_id"])


@router.post("/favorites", response_model=FavoriteOut, status_code=status.HTTP_201_CREATED)
async def add_favorite(
    body: FavoriteCreate,
    response: Response,
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    favorite, created = await service.add_favorite(
        db,
        org_id=current_user["org_id"],
        user_id=current_user["user_id"],
        item_type=body.item_type,
        item_id=body.item_id,
        label=body.label,
    )
    if not created:
        response.status_code = status.HTTP_200_OK
    return favorite


@router.get("/favorites/lookup", response_model=FavoriteLookupOut)
async def lookup_favorite(
    item_type: Literal["book", "project", "page"] = Query(...),
    item_id: str = Query(..., min_length=1, max_length=255),
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    return await service.lookup_favorite(db, user_id=current_user["user_id"], item_type=item_type, item_id=item_id)


@router.delete("/favorites/{favorite_id}", status_code=status.HTTP_204_NO_CONTENT)
async def remove_favorite(
    favorite_id: uuid.UUID,
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    await service.remove_favorite(db, user_id=current_user["user_id"], favorite_id=favorite_id)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.get("/onboarding", response_model=OnboardingOut)
async def get_onboarding(
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    return await service.get_onboarding(db, org_id=current_user["org_id"], user_id=current_user["user_id"])


@router.put("/onboarding", response_model=OnboardingOut)
async def save_onboarding(
    body: OnboardingUpdate,
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    return await service.save_onboarding(
        db,
        org_id=current_user["org_id"],
        user_id=current_user["user_id"],
        state=body.status,
        step=body.step,
        project_id=body.project_id,
    )
