"""Settings service: organization.

Moved verbatim from app/modules/settings/service.py by the P-00 settings split.
"""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.organization import Organization
from app.models.user import User


async def get_org_settings(db: AsyncSession, org_id: UUID) -> dict:
    """Get organization settings."""
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()

    if not org:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")

    # Get team members (users in the organization)
    users_result = await db.execute(select(User).where(User.org_id == org_id, User.deleted_at.is_(None)))
    users = users_result.scalars().all()

    team_members = [
        {
            "id": str(user.id),
            "name": user.name,
            "email": user.email,
            "role": user.role.value if hasattr(user.role, "value") else str(user.role),
            "avatar_url": user.avatar_url,
        }
        for user in users
    ]

    settings = org.settings or {}

    return {
        "name": org.name,
        "website": settings.get("website"),
        "industry": settings.get("industry"),
        "imprint_name": settings.get("imprint_name"),
        "publisher_id": settings.get("publisher_id"),
        "default_genre": settings.get("default_genre"),
        "default_marketplace": settings.get("default_marketplace"),
        "default_currency": settings.get("default_currency", "USD"),
        "team_members": team_members,
    }


async def update_org_settings(db: AsyncSession, org_id: UUID, data: dict) -> dict:
    """Update organization settings."""
    result = await db.execute(select(Organization).where(Organization.id == org_id))
    org = result.scalar_one_or_none()

    if not org:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Organization not found")

    # Update name if provided
    if data.get("name") is not None:
        org.name = data["name"]

    # Update settings JSONB field
    current_settings = org.settings or {}

    if data.get("website") is not None:
        current_settings["website"] = data["website"]
    if data.get("industry") is not None:
        current_settings["industry"] = data["industry"]
    if data.get("imprint_name") is not None:
        current_settings["imprint_name"] = data["imprint_name"]
    if data.get("default_genre") is not None:
        current_settings["default_genre"] = data["default_genre"]
    if data.get("default_marketplace") is not None:
        current_settings["default_marketplace"] = data["default_marketplace"]
    if data.get("default_currency") is not None:
        current_settings["default_currency"] = data["default_currency"]

    org.settings = current_settings
    await db.commit()
    await db.refresh(org)

    return await get_org_settings(db, org_id)
