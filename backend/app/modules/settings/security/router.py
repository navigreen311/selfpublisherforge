"""Settings API: security routes (mounted under /api/v1/settings by the aggregator).

Moved verbatim from app/modules/settings/router.py by the P-00 settings split.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_session_user
from app.database import get_db
from app.modules.settings.schemas import (
    ChangePasswordRequest,
    LoginHistoryEntry,
    SessionInfo,
)
from app.modules.settings.security import service
from app.modules.settings.security.schemas import Disable2FARequest, Enable2FAResponse

# Every route here manages the caller's own credentials or sessions, so an
# API key may not call them (require_session_user answers 403): a leaked key
# must not be able to change the password, strip MFA or end the owner's
# sessions.

router = APIRouter()


@router.post("/security/change-password")
async def change_password(
    data: ChangePasswordRequest,
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    """Change user password."""
    return await service.change_password(
        db,
        current_user["user_id"],
        data.current_password,
        data.new_password,
        current_session_id=current_user.get("session_id"),
    )


@router.post("/security/enable-2fa", response_model=Enable2FAResponse)
async def enable_2fa(
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    """Enable two-factor authentication."""
    return await service.enable_2fa(db, current_user["user_id"])


@router.post("/security/disable-2fa")
async def disable_2fa(
    data: Disable2FARequest,
    request: Request,
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    """Disable two-factor authentication (requires the password and a current code)."""
    return await service.disable_2fa(
        db,
        current_user["user_id"],
        password=data.password,
        code=data.code,
        ip_address=request.client.host if request.client else None,
    )


@router.get("/security/sessions", response_model=list[SessionInfo])
async def get_sessions(
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    """Get all active sessions."""
    return await service.get_sessions(db, current_user["user_id"], current_user.get("session_id"))


@router.delete("/security/sessions/{session_id}")
async def revoke_session(
    session_id: UUID,
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    """Revoke a specific session."""
    return await service.revoke_session(db, current_user["user_id"], session_id)


@router.delete("/security/sessions")
async def revoke_all_sessions(
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    """Revoke all sessions except current."""
    return await service.revoke_all_sessions(db, current_user["user_id"], current_user.get("session_id"))


@router.get("/security/login-history", response_model=list[LoginHistoryEntry])
async def get_login_history(
    current_user: dict = Depends(require_session_user),
    db: AsyncSession = Depends(get_db),
):
    """Get login history."""
    return await service.get_login_history(db, current_user["user_id"])
