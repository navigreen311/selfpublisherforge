"""Settings API: api keys routes (mounted under /api/v1/settings by the aggregator).

Moved verbatim from app/modules/settings/router.py by the P-00 settings split.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role
from app.database import get_db
from app.modules.settings.api_keys import service
from app.modules.settings.schemas import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyResponse,
)

router = APIRouter()


@router.get("/api-keys", response_model=list[ApiKeyResponse])
async def list_api_keys(
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """List all API keys (admin/owner only)."""
    return await service.list_api_keys(db, current_user["user_id"], current_user["org_id"])


@router.post("/api-keys", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    data: ApiKeyCreateRequest,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Create a new API key (admin/owner only)."""
    return await service.create_api_key(db, current_user["user_id"], current_user["org_id"], data.model_dump())


@router.delete("/api-keys/{key_id}")
async def delete_api_key(
    key_id: UUID,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Delete an API key (admin/owner only)."""
    return await service.delete_api_key(db, current_user["user_id"], key_id, org_id=current_user["org_id"])


@router.post("/api-keys/{key_id}/regenerate", response_model=ApiKeyCreatedResponse)
async def regenerate_api_key(
    key_id: UUID,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Regenerate an API key (admin/owner only)."""
    return await service.regenerate_api_key(db, current_user["user_id"], key_id, org_id=current_user["org_id"])
