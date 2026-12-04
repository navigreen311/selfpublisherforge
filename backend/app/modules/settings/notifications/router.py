"""Settings API: notifications routes (mounted under /api/v1/settings by the aggregator).

Reads and writes the ``notification_preferences`` table (decision D-8), the
same rows notification delivery honours. Always the caller's own preferences:
the user comes from the token, never from the request.
"""

from fastapi import APIRouter, Depends
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user
from app.database import get_db
from app.modules.settings.notifications import service
from app.modules.settings.notifications.schemas import (
    NotificationSettingsResponse,
    NotificationSettingsUpdate,
)

router = APIRouter()


@router.get("/notifications", response_model=NotificationSettingsResponse)
async def get_notification_prefs(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Get the caller's notification preferences, quiet hours and timezone."""
    return await service.get_notification_prefs(db, current_user["user_id"])


@router.patch("/notifications", response_model=NotificationSettingsResponse)
async def update_notification_prefs(
    data: NotificationSettingsUpdate,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    """Update the caller's notification preferences (partial; see the schema)."""
    return await service.update_notification_prefs(db, current_user["user_id"], data.model_dump(exclude_unset=True))
