"""Settings API: organization routes (mounted under /api/v1/settings by the aggregator).

Moved verbatim from app/modules/settings/router.py by the P-00 settings split.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role
from app.database import get_db
from app.modules.settings.organization import service
from app.modules.settings.schemas import (
    OrgSettingsResponse,
    OrgSettingsUpdateRequest,
)

router = APIRouter()

# D-3 role vocabulary; module-local on purpose (no shared constants file).
WRITE_ROLES = ("owner", "admin", "editor", "writer")


@router.get("/organization", response_model=OrgSettingsResponse)
async def get_org_settings(
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Get organization settings."""
    return await service.get_org_settings(db, current_user["org_id"])


@router.patch("/organization", response_model=OrgSettingsResponse)
async def update_org_settings(
    data: OrgSettingsUpdateRequest,
    current_user: dict = Depends(require_role("admin", "owner")),
    db: AsyncSession = Depends(get_db),
):
    """Update organization settings (admin/owner only)."""
    return await service.update_org_settings(db, current_user["org_id"], data.model_dump(exclude_unset=True))
