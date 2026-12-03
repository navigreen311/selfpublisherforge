"""Settings service: notifications.

Moved verbatim from app/modules/settings/service.py by the P-00 settings split.
"""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User


async def get_notification_prefs(db: AsyncSession, user_id: UUID) -> dict:
    """Get notification preferences for user."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    prefs = user.preferences or {}
    notification_prefs = prefs.get(
        "notifications",
        {
            "email": {
                "book_published": True,
                "production_complete": True,
                "marketing_updates": False,
            },
            "push": {
                "book_published": True,
                "production_complete": False,
                "marketing_updates": False,
            },
        },
    )

    return {
        "preferences": notification_prefs,
        "quiet_hours_start": prefs.get("quiet_hours_start"),
        "quiet_hours_end": prefs.get("quiet_hours_end"),
    }


async def update_notification_prefs(db: AsyncSession, user_id: UUID, data: dict) -> dict:
    """Update notification preferences for user."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    current_prefs = user.preferences or {}

    if data.get("preferences") is not None:
        current_prefs["notifications"] = data["preferences"]
    if data.get("quiet_hours_start") is not None:
        current_prefs["quiet_hours_start"] = data["quiet_hours_start"]
    if data.get("quiet_hours_end") is not None:
        current_prefs["quiet_hours_end"] = data["quiet_hours_end"]

    user.preferences = current_prefs
    await db.commit()

    return await get_notification_prefs(db, user_id)
