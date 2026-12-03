"""
FastAPI dependency injection utilities.

Provides ``get_current_user`` for JWT-based authentication and
``require_role`` for role-based access control.
"""

from __future__ import annotations

from uuid import UUID

from fastapi import Depends, HTTPException, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.security import decode_token
from app.core.tenant import set_current_org
from app.database import get_db

security = HTTPBearer()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Extract and validate the current user from a JWT bearer token.

    Returns a dict with ``user_id``, ``org_id``, ``role`` and ``session_id``
    keys. ``org_id`` is always a UUID, never None — see below.

    A valid signature is not enough. The token must also be:

    * an **access** token — refresh tokens are long-lived and carry
      ``type: "refresh"``; accepting them here turned a 7-day credential into
      a bearer token for every route;
    * for a user who still exists, is not soft-deleted, and is active;
    * bound to a login session (``sid`` claim) that belongs to that user and
      has not been revoked. Tokens minted before session binding existed have
      no ``sid`` and are rejected, which forces one re-login after deploy —
      otherwise "revoke session" could never reach them.

    The role and organization are read from the database, not trusted from
    the token, so a demotion takes effect on the next request rather than
    when the token expires.

    Raises
    ------
    HTTPException(401)
        If any of the above does not hold.
    """
    try:
        payload = decode_token(credentials.credentials)
    except ValueError as e:
        raise _unauthorized("Invalid token") from e

    if payload.get("type") != "access":
        raise _unauthorized("Invalid token type: an access token is required")

    user_id_raw = payload.get("sub")
    if not user_id_raw:
        raise _unauthorized("Invalid token: missing subject")
    org_id_raw = payload.get("org_id", "")
    if not org_id_raw:
        # Every tenant-scoped query in this codebase reads
        # current_user["org_id"] and passes it straight into a filter.
        # Returning None here meant those became `org_id IS NULL` rather
        # than a refusal, across ~470 call sites. A token with no
        # organization cannot be used for anything, so reject it at the
        # boundary instead.
        raise _unauthorized("Invalid token: missing organization")
    session_id_raw = payload.get("sid")
    if not session_id_raw:
        raise _unauthorized("Session expired: please sign in again")

    try:
        user_id = UUID(str(user_id_raw))
        org_id = UUID(str(org_id_raw))
        session_id = UUID(str(session_id_raw))
    except ValueError as e:
        raise _unauthorized("Invalid token") from e

    from sqlalchemy import and_, select

    from app.models.user import User, UserSession

    # One round trip: the user, plus the session only if it is this user's.
    row = (
        await db.execute(
            select(
                User.org_id,
                User.role,
                User.is_active,
                User.deleted_at,
                UserSession.id,
                UserSession.revoked_at,
                UserSession.deleted_at,
            )
            .outerjoin(
                UserSession,
                and_(UserSession.id == session_id, UserSession.user_id == User.id),
            )
            .where(User.id == user_id)
        )
    ).first()

    if row is None:
        raise _unauthorized("User not found")
    db_org_id, db_role, is_active, user_deleted_at, sess_id, revoked_at, sess_deleted_at = row
    if user_deleted_at is not None or not is_active:
        raise _unauthorized("Account is inactive")
    if db_org_id != org_id:
        raise _unauthorized("Invalid token: organization mismatch")
    if sess_id is None or revoked_at is not None or sess_deleted_at is not None:
        raise _unauthorized("Session has been revoked")

    if db_role is None:
        role = "viewer"
    else:
        role = db_role.value if hasattr(db_role, "value") else str(db_role)

    # Tenant guard (D-6): from here on, every ORM query this request makes
    # against a TenantModel table is filtered to this organization. The
    # context lives in the request's task, so it ends with the request.
    set_current_org(org_id)
    return {
        "user_id": user_id,
        "org_id": org_id,
        "role": role,
        "session_id": session_id,
    }


def require_role(*roles: str):
    """Create a FastAPI dependency that enforces role-based access.

    Usage::

        @router.get("/admin")
        async def admin_endpoint(user=Depends(require_role("admin", "owner"))):
            ...
    """

    async def role_checker(
        current_user: dict = Depends(get_current_user),
    ) -> dict:
        if current_user["role"] not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return role_checker


async def require_platform_admin(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Require the caller to be a platform administrator.

    Distinct from ``require_role("admin", "owner")``, which asks about a role
    *within an organization*. Everything under ``/admin`` is platform-wide —
    it lists users across every tenant and sets global feature flags — so an
    organization role is the wrong question to ask there.

    The bit is read from the database rather than the token, so revoking it
    takes effect on the next request instead of whenever the access token
    happens to expire.
    """
    from sqlalchemy import select

    from app.models.user import User

    result = await db.execute(select(User.is_platform_admin).where(User.id == current_user["user_id"]))
    if not result.scalar_one_or_none():
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="Platform administrator access required",
        )
    return current_user
