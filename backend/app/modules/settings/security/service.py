"""Settings service: security.

Moved verbatim from app/modules/settings/service.py by the P-00 settings split.
"""

from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.security import hash_password, verify_password
from app.models.user import User
from app.modules.auth import service as auth_service
from app.modules.users.service import UserService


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
