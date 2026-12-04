"""
FastAPI dependency injection utilities.

Provides ``get_current_user`` (JWT access token or API key),
``require_role`` for role-based access control, ``require_session_user`` for
actions API keys may not perform, and ``authenticate_websocket`` so sockets
run exactly the same checks as HTTP routes.
"""

from __future__ import annotations

from collections.abc import AsyncIterator
from contextlib import asynccontextmanager, suppress
from uuid import UUID

from fastapi import Depends, HTTPException, WebSocket, status
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from app.core.security import decode_token
from app.core.tenant import set_current_org
from app.database import get_db

security = HTTPBearer()


def _unauthorized(detail: str) -> HTTPException:
    return HTTPException(status_code=status.HTTP_401_UNAUTHORIZED, detail=detail)


async def resolve_principal(db: AsyncSession, token: str | None) -> dict:
    """Authenticate a raw bearer credential: the ONE check every entry point uses.

    HTTP routes reach it through ``get_current_user``; WebSockets through
    ``authenticate_websocket``. It accepts either

    * a JWT **access** token bound to a live session (see below), or
    * an API key, ``spf_...`` (see ``app.modules.users.api_keys``).

    Returns ``{"user_id", "org_id", "role", "session_id"}`` (``session_id``
    is None for an API key, which adds ``"api_key_id"``). Does **not** set
    the tenant context; callers do, for as long as they act for this caller.

    A valid JWT signature is not enough. The token must also be:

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
    if not token:
        raise _unauthorized("Missing authentication token")

    from app.modules.users.api_keys import ApiKeyAuthError, authenticate_api_key, looks_like_api_key

    if looks_like_api_key(token):
        try:
            return await authenticate_api_key(db, token)
        except ApiKeyAuthError as e:
            raise _unauthorized(str(e)) from e

    try:
        payload = decode_token(token)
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

    return {
        "user_id": user_id,
        "org_id": org_id,
        "role": role,
        "session_id": session_id,
    }


async def get_current_user(
    credentials: HTTPAuthorizationCredentials = Depends(security),
    db: AsyncSession = Depends(get_db),
) -> dict:
    """Authenticate the request's ``Authorization: Bearer <credential>``.

    The credential is a JWT access token or an API key (``spf_...``); see
    ``resolve_principal`` for every check. On success the tenant guard is
    scoped to the caller's organization for the rest of the request.
    """
    principal = await resolve_principal(db, credentials.credentials)
    # Tenant guard (D-6): from here on, every ORM query this request makes
    # against a TenantModel table is filtered to this organization. The
    # context lives in the request's task, so it ends with the request.
    set_current_org(principal["org_id"])
    return principal


async def require_session_user(current_user: dict = Depends(get_current_user)) -> dict:
    """Like ``get_current_user``, but refuse API keys (403).

    For actions that mint or remove credentials (API keys, MFA, password,
    sessions): a leaked key must not be able to make itself permanent or lock
    the owner out.
    """
    if current_user.get("api_key_id") is not None:
        raise HTTPException(
            status_code=status.HTTP_403_FORBIDDEN,
            detail="This action requires signing in; API keys cannot perform it",
        )
    return current_user


def require_session_role(*roles: str):
    """``require_role`` for interactive sessions only (API keys get 403)."""

    async def role_checker(current_user: dict = Depends(require_session_user)) -> dict:
        if current_user["role"] not in roles:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="Insufficient permissions",
            )
        return current_user

    return role_checker


# ---------------------------------------------------------------------------
# WebSockets
# ---------------------------------------------------------------------------


@asynccontextmanager
async def connection_db(conn: HTTPConnection) -> AsyncIterator[AsyncSession]:
    """A short-lived DB session for a WebSocket handler.

    A WebSocket route that declared ``Depends(get_db)`` would hold one pooled
    connection for the whole life of the socket. This opens one only for the
    duration of the ``async with`` block, through the same ``get_db``
    provider (honouring ``app.dependency_overrides``, so tests reach their
    database): committed if the block succeeds, rolled back if it raises.
    """
    provider = conn.app.dependency_overrides.get(get_db, get_db)
    agen = provider()
    db = await agen.__anext__()
    try:
        yield db
    except BaseException:
        await agen.aclose()
        raise
    else:
        with suppress(StopAsyncIteration):
            await agen.__anext__()


async def authenticate_websocket(websocket: WebSocket, token: str | None) -> dict | None:
    """Authenticate a WebSocket with the same checks as ``get_current_user``.

    On success returns the principal and scopes the tenant guard to the
    caller's organization for the rest of the handler (the socket's
    lifetime: each connection runs in its own task). On failure closes the
    socket with 1008 (policy violation) and returns None.
    """
    try:
        async with connection_db(websocket) as db:
            principal = await resolve_principal(db, token)
    except HTTPException as exc:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason=str(exc.detail)[:120])
        return None
    set_current_org(principal["org_id"])
    return principal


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
