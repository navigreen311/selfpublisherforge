"""Settings API: webhooks routes (mounted under /api/v1/settings by the aggregator).

Moved verbatim from app/modules/settings/router.py by the P-00 settings split.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role
from app.database import get_db
from app.modules.settings.schemas import (
    WebhookCreateRequest,
    WebhookResponse,
    WebhookUpdateRequest,
)
from app.modules.settings.webhooks import service

router = APIRouter()


@router.get("/webhooks", response_model=list[WebhookResponse])
async def list_webhooks(
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """List all webhooks (admin/owner only)."""
    return await service.list_webhooks(db, current_user["org_id"])


@router.post("/webhooks", response_model=WebhookResponse, status_code=status.HTTP_201_CREATED)
async def create_webhook(
    data: WebhookCreateRequest,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Create a new webhook (admin/owner only)."""
    return await service.create_webhook(db, current_user["org_id"], data.model_dump())


@router.patch("/webhooks/{webhook_id}", response_model=WebhookResponse)
async def update_webhook(
    webhook_id: UUID,
    data: WebhookUpdateRequest,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Update a webhook (admin/owner only)."""
    return await service.update_webhook(db, current_user["org_id"], webhook_id, data.model_dump(exclude_unset=True))


@router.delete("/webhooks/{webhook_id}")
async def delete_webhook(
    webhook_id: UUID,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Delete a webhook (admin/owner only)."""
    return await service.delete_webhook(db, current_user["org_id"], webhook_id)


@router.post("/webhooks/{webhook_id}/test")
async def test_webhook(
    webhook_id: UUID,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Test a webhook (admin/owner only)."""
    return await service.test_webhook(db, current_user["org_id"], webhook_id)
