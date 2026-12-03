"""Settings service: api keys.

Moved verbatim from app/modules/settings/service.py by the P-00 settings split.
"""

import secrets
from datetime import UTC, datetime
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import hash_password
from app.models.user import ApiKey


async def list_api_keys(db: AsyncSession, user_id: UUID, org_id: UUID) -> list[dict]:
    """List all API keys for organization."""
    result = await db.execute(select(ApiKey).where(ApiKey.org_id == org_id, ApiKey.deleted_at.is_(None)))
    keys = result.scalars().all()

    return [
        {
            "id": key.id,
            "name": key.name,
            "key_prefix": key.prefix,
            "permissions": key.scopes or ["read"],
            "last_used_at": key.last_used_at,
            "created_at": key.created_at,
        }
        for key in keys
    ]


async def create_api_key(db: AsyncSession, user_id: UUID, org_id: UUID, data: dict) -> dict:
    """Create a new API key."""
    # Generate random API key
    raw_key = f"spf_{secrets.token_urlsafe(32)}"
    key_hash = hash_password(raw_key)
    prefix = raw_key[:12]

    api_key = ApiKey(
        org_id=org_id,
        created_by=user_id,
        key_hash=key_hash,
        prefix=prefix,
        name=data["name"],
        scopes=data.get("permissions", ["read"]),
        is_active=True,
    )

    db.add(api_key)
    await db.commit()
    await db.refresh(api_key)

    return {
        "id": api_key.id,
        "name": api_key.name,
        "key": raw_key,  # Only shown once
        "permissions": api_key.scopes or ["read"],
    }


async def delete_api_key(db: AsyncSession, user_id: UUID, key_id: UUID, org_id: UUID | None = None) -> dict:
    """Delete (soft delete) an API key."""
    query = select(ApiKey).where(ApiKey.id == key_id, ApiKey.deleted_at.is_(None))
    if org_id is not None:
        # Scope to the caller's organization: an admin of one org must not be
        # able to delete or regenerate another org's key by guessing its id.
        query = query.where(ApiKey.org_id == org_id)
    result = await db.execute(query)
    api_key = result.scalar_one_or_none()

    if not api_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")

    api_key.deleted_at = datetime.now(UTC)
    await db.commit()

    return {"message": "API key deleted successfully"}


async def regenerate_api_key(db: AsyncSession, user_id: UUID, key_id: UUID, org_id: UUID | None = None) -> dict:
    """Regenerate an API key."""
    query = select(ApiKey).where(ApiKey.id == key_id, ApiKey.deleted_at.is_(None))
    if org_id is not None:
        # Scope to the caller's organization: an admin of one org must not be
        # able to delete or regenerate another org's key by guessing its id.
        query = query.where(ApiKey.org_id == org_id)
    result = await db.execute(query)
    api_key = result.scalar_one_or_none()

    if not api_key:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="API key not found")

    # Generate new key
    raw_key = f"spf_{secrets.token_urlsafe(32)}"
    key_hash = hash_password(raw_key)
    prefix = raw_key[:12]

    api_key.key_hash = key_hash
    api_key.prefix = prefix
    await db.commit()
    await db.refresh(api_key)

    return {
        "id": api_key.id,
        "name": api_key.name,
        "key": raw_key,  # Only shown once
        "permissions": api_key.scopes or ["read"],
    }
