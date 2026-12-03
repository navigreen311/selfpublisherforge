"""Settings API: notifications routes (mounted under /api/v1/settings by the aggregator).

Moved verbatim from app/modules/settings/router.py by the P-00 settings split.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.database import get_db
from app.modules.settings.notifications import service
from app.modules.settings.schemas import (
    NotificationPrefsResponse,
    NotificationPrefsUpdateRequest,
)

router = APIRouter()


@router.get("/notifications", response_model=NotificationPrefsResponse)
async def get_notification_prefs(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get notification preferences."""
    return await service.get_notification_prefs(db, current_user["user_id"])


@router.patch("/notifications", response_model=NotificationPrefsResponse)
async def update_notification_prefs(
    data: NotificationPrefsUpdateRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update notification preferences."""
    return await service.update_notification_prefs(db, current_user["user_id"], data.model_dump(exclude_unset=True))
