"""Settings API: api keys routes (mounted under /api/v1/settings by the aggregator).

Backed by ``app.modules.users.api_keys`` (the single implementation). Only an
owner or admin, signed in interactively, may list or manage keys: an API key
cannot mint, regenerate or revoke keys (``require_session_role``), so a leaked
key cannot make itself permanent.

Using a key: ``Authorization: Bearer spf_...`` on any API route.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_session_role
from app.database import get_db
from app.modules.settings.api_keys import service
from app.modules.settings.api_keys.schemas import (
    ApiKeyCreatedResponse,
    ApiKeyCreateRequest,
    ApiKeyResponse,
)

router = APIRouter()

_manage = require_session_role("admin", "owner")


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


@router.get("/api-keys", response_model=list[ApiKeyResponse])
async def list_api_keys(
    current_user: dict = Depends(_manage),
    db: AsyncSession = Depends(get_db),
):
    """List the organization's API keys (admin/owner only)."""
    return await service.list_api_keys(db, current_user["user_id"], current_user["org_id"])


@router.post("/api-keys", response_model=ApiKeyCreatedResponse, status_code=status.HTTP_201_CREATED)
async def create_api_key(
    data: ApiKeyCreateRequest,
    request: Request,
    current_user: dict = Depends(_manage),
    db: AsyncSession = Depends(get_db),
):
    """Create a new API key owned by the caller (admin/owner only). The key is shown once."""
    return await service.create_api_key(
        db, current_user["user_id"], current_user["org_id"], data.model_dump(), ip=_ip(request)
    )


@router.delete("/api-keys/{key_id}")
async def delete_api_key(
    key_id: UUID,
    request: Request,
    current_user: dict = Depends(_manage),
    db: AsyncSession = Depends(get_db),
):
    """Revoke an API key (admin/owner only). It stops authenticating immediately."""
    return await service.delete_api_key(
        db, current_user["user_id"], key_id, org_id=current_user["org_id"], ip=_ip(request)
    )


@router.post("/api-keys/{key_id}/regenerate", response_model=ApiKeyCreatedResponse)
async def regenerate_api_key(
    key_id: UUID,
    request: Request,
    current_user: dict = Depends(_manage),
    db: AsyncSession = Depends(get_db),
):
    """Replace an API key's secret (admin/owner only). The old secret stops working."""
    return await service.regenerate_api_key(
        db, current_user["user_id"], key_id, org_id=current_user["org_id"], ip=_ip(request)
    )
