"""Settings service: API keys.

Delegates to ``app.modules.users.api_keys``, the single key implementation
(SHA-256 lookup hash, org + owner scoped, revocable, audited). This module
only maps it onto the field names the settings API has always used
(``key_prefix``, ``permissions``). Keys used to be bcrypt-hashed here, which
made them impossible to look up, so no key minted here ever authenticated.
"""

from typing import Any
from uuid import UUID

from fastapi import HTTPException
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.users import api_keys


def _listing(key: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": key["id"],
        "name": key["name"],
        "key_prefix": key["prefix"],
        "permissions": key["scopes"],
        "last_used_at": key["last_used_at"],
        "expires_at": key["expires_at"],
        "created_at": key["created_at"],
    }


def _created(key: dict[str, Any]) -> dict[str, Any]:
    return {
        "id": key["id"],
        "name": key["name"],
        "key": key["key"],  # shown once
        "key_prefix": key["prefix"],
        "permissions": key["scopes"],
        "expires_at": key["expires_at"],
    }


def _http(exc: AppException) -> HTTPException:
    return HTTPException(status_code=exc.status_code, detail=exc.message)


async def list_api_keys(db: AsyncSession, user_id: UUID, org_id: UUID) -> list[dict]:
    """List the organization's live API keys."""
    return [_listing(k) for k in await api_keys.list_api_keys(db, org_id)]


async def create_api_key(db: AsyncSession, user_id: UUID, org_id: UUID, data: dict, ip: str | None = None) -> dict:
    """Create a key owned by the caller in the caller's organization."""
    key = await api_keys.create_api_key(
        db,
        org_id=org_id,
        owner_user_id=user_id,
        name=data["name"],
        scopes=data.get("permissions"),
        expires_in_days=data.get("expires_in_days"),
        ip=ip,
    )
    await db.commit()
    return _created(key)


async def delete_api_key(db: AsyncSession, user_id: UUID, key_id: UUID, org_id: UUID, ip: str | None = None) -> dict:
    """Revoke an API key of the caller's organization (404 for any other)."""
    try:
        await api_keys.revoke_api_key(db, org_id=org_id, key_id=key_id, actor_user_id=user_id, ip=ip)
    except AppException as exc:
        raise _http(exc) from exc
    await db.commit()
    return {"message": "API key deleted successfully"}


async def regenerate_api_key(
    db: AsyncSession, user_id: UUID, key_id: UUID, org_id: UUID, ip: str | None = None
) -> dict:
    """Replace the secret of an API key of the caller's organization."""
    try:
        key = await api_keys.regenerate_api_key(db, org_id=org_id, key_id=key_id, actor_user_id=user_id, ip=ip)
    except AppException as exc:
        raise _http(exc) from exc
    await db.commit()
    return _created(key)
