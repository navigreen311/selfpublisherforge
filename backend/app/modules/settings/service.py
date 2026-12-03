"""Settings service layer."""

import secrets
from datetime import UTC, datetime
from uuid import UUID, uuid4

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.security import hash_password, verify_password
from app.models.organization import Organization
from app.models.user import ApiKey, User
from app.modules.auth import service as auth_service
from app.modules.users.service import UserService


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
            "role": user.role.value,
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


async def change_password(
    db: AsyncSession,
    user_id: UUID,
    current_pw: str,
    new_pw: str,
    current_session_id: UUID | None = None,
) -> dict:
    """Change user password and sign out every other session."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    # Verify current password
    if not verify_password(current_pw, user.password_hash):
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail="Current password is incorrect")

    # Update to new password
    user.password_hash = hash_password(new_pw)
    # Whoever knew the old password may hold a session; keep only this one.
    await UserService.revoke_other_sessions(db, user_id, current_session_id)
    await db.commit()

    return {"message": "Password changed successfully"}


async def enable_2fa(db: AsyncSession, user_id: UUID) -> dict:
    """Start 2FA enrolment for the user.

    Delegates to the auth module's real TOTP setup: a base32 secret plus
    backup codes are stored, but 2FA is **not** switched on until the user
    proves they can generate a code via ``POST /api/v1/auth/mfa/verify``.
    (This endpoint used to store a random non-TOTP string and set
    ``mfa_enabled`` immediately, which locked the user out of login.)
    """
    try:
        setup = await auth_service.setup_mfa(db, user_id=user_id)
    except AppException as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    await db.commit()
    return {
        "secret": setup.secret,
        "qr_code_url": setup.qr_code_url,
        "backup_codes": setup.backup_codes,
    }


async def disable_2fa(db: AsyncSession, user_id: UUID) -> dict:
    """Disable 2FA for user."""
    result = await db.execute(select(User).where(User.id == user_id))
    user = result.scalar_one_or_none()

    if not user:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")

    user.mfa_enabled = False
    user.mfa_secret = None
    user.mfa_backup_codes = None
    await db.commit()

    return {"message": "2FA disabled successfully"}


def _describe_user_agent(user_agent: str | None) -> tuple[str, str, str]:
    """Best-effort (device, browser, os) from a User-Agent string.

    Substring checks only — no regex, so nothing here can backtrack.
    """
    ua = (user_agent or "")[:512]
    if not ua:
        return "Unknown", "Unknown", "Unknown"

    if "Edg/" in ua:
        browser = "Edge"
    elif "OPR/" in ua or "Opera" in ua:
        browser = "Opera"
    elif "Firefox/" in ua:
        browser = "Firefox"
    elif "Chrome/" in ua or "CriOS/" in ua:
        browser = "Chrome"
    elif "Safari/" in ua:
        browser = "Safari"
    else:
        browser = "Other"

    if "iPhone" in ua or "iPad" in ua:
        os_name = "iOS"
    elif "Android" in ua:
        os_name = "Android"
    elif "Windows" in ua:
        os_name = "Windows"
    elif "Mac OS X" in ua or "Macintosh" in ua:
        os_name = "macOS"
    elif "Linux" in ua:
        os_name = "Linux"
    else:
        os_name = "Other"

    device = "Mobile" if ("Mobi" in ua or os_name in ("iOS", "Android")) else "Desktop"
    return device, browser, os_name


async def get_sessions(db: AsyncSession, user_id: UUID, current_session_id: UUID | None = None) -> list[dict]:
    """Get all live sessions for the user, from the session store."""
    rows = await UserService.list_active_session_rows(db, user_id)
    sessions = []
    for row in rows:
        device, browser, os_name = _describe_user_agent(row.user_agent)
        sessions.append(
            {
                "id": row.id,
                "device": device,
                "browser": browser,
                "os": os_name,
                "ip_address": row.ip_address or "Unknown",
                # No IP geolocation is done; say so rather than invent a city.
                "location": "Unknown",
                "is_current": current_session_id is not None and row.id == current_session_id,
                "last_active_at": row.last_active_at or row.created_at,
            }
        )
    return sessions


async def revoke_session(db: AsyncSession, user_id: UUID, session_id: UUID) -> dict:
    """Revoke one of the user's sessions. 404 if it is not theirs or already revoked."""
    try:
        await UserService.revoke_session(db, user_id, session_id)
    except AppException as exc:
        raise HTTPException(status_code=exc.status_code, detail=exc.message) from exc
    await db.commit()
    return {"message": "Session revoked successfully"}


async def revoke_all_sessions(db: AsyncSession, user_id: UUID, current_session_id: UUID | None = None) -> dict:
    """Revoke all of the user's sessions except the one making the request."""
    revoked = await UserService.revoke_other_sessions(db, user_id, current_session_id)
    await db.commit()
    return {"message": "All other sessions revoked successfully", "revoked": revoked}


async def get_login_history(db: AsyncSession, user_id: UUID) -> list[dict]:
    """Successful logins for the user, newest first (one per session created).

    Failed login attempts are not recorded anywhere yet, so every entry here
    has ``success: True``.
    """
    rows = await UserService.list_login_rows(db, user_id)
    history = []
    for row in rows:
        device, browser, _os = _describe_user_agent(row.user_agent)
        history.append(
            {
                "id": row.id,
                "device": device,
                "browser": browser,
                "ip_address": row.ip_address or "Unknown",
                "location": "Unknown",
                "success": True,
                "created_at": row.created_at,
            }
        )
    return history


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


async def list_webhooks(db: AsyncSession, org_id: UUID) -> list[dict]:
    """List all webhooks for organization."""
    # Mock data - in production, query Webhook model
    return [
        {
            "id": uuid4(),
            "url": "https://example.com/webhook",
            "events": ["book.published", "book.updated"],
            "status": "active",
            "last_delivery_at": datetime.now(UTC),
            "last_response_code": 200,
            "created_at": datetime.now(UTC),
        },
    ]


async def create_webhook(db: AsyncSession, org_id: UUID, data: dict) -> dict:
    """Create a new webhook."""
    # Mock implementation - in production, create Webhook record
    webhook_id = uuid4()
    return {
        "id": webhook_id,
        "url": data["url"],
        "events": data["events"],
        "status": "active",
        "last_delivery_at": None,
        "last_response_code": None,
        "created_at": datetime.now(UTC),
    }


async def update_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID, data: dict) -> dict:
    """Update a webhook."""
    # Mock implementation - in production, update Webhook record
    return {
        "id": webhook_id,
        "url": data.get("url", "https://example.com/webhook"),
        "events": data.get("events", ["book.published"]),
        "status": data.get("status", "active"),
        "last_delivery_at": datetime.now(UTC),
        "last_response_code": 200,
        "created_at": datetime.now(UTC),
    }


async def delete_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID) -> dict:
    """Delete a webhook."""
    # Mock implementation - in production, soft delete Webhook record
    return {"message": "Webhook deleted successfully"}


async def test_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID) -> dict:
    """Test a webhook by sending a test payload."""
    # Mock implementation - in production, send actual HTTP request
    return {
        "success": True,
        "status_code": 200,
        "response_time_ms": 123,
    }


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
