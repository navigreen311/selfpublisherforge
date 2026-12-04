"""Unit tests for WebSocket authentication.

P-01 rewrote this file. It used to test ``realtime.router._authenticate_ws``,
which only checked a JWT signature and (as its own test said) accepted
refresh tokens. Sockets now authenticate through
``app.core.dependencies.resolve_principal`` — the same function behind
``get_current_user`` — so these cases assert that it refuses every malformed
or wrong-type credential *before* touching the database. The database-backed
checks (live session, active user, org match, room ownership) are in
``tests/integration/test_p01_websocket_auth.py``.
"""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import AsyncMock

import jwt
import pytest
from fastapi import HTTPException

from app.config import get_settings
from app.core.dependencies import resolve_principal
from app.core.security import create_access_token, create_refresh_token

_SID = "00000000-0000-0000-0000-0000000000aa"
_UID = "00000000-0000-0000-0000-0000000000bb"
_ORG = "00000000-0000-0000-0000-0000000000cc"


async def _refused(token: str | None) -> str:
    db = AsyncMock()
    with pytest.raises(HTTPException) as exc:
        await resolve_principal(db, token)
    assert exc.value.status_code == 401
    db.execute.assert_not_called()
    return str(exc.value.detail)


@pytest.mark.asyncio
@pytest.mark.parametrize("token", [None, ""])
async def test_missing_token(token) -> None:
    assert "Missing" in await _refused(token)


@pytest.mark.asyncio
async def test_malformed_token() -> None:
    assert "Invalid token" in await _refused("not-a-valid-jwt-token")


@pytest.mark.asyncio
async def test_expired_token() -> None:
    token = create_access_token({"sub": _UID, "org_id": _ORG, "sid": _SID}, expires_delta=timedelta(seconds=-10))
    assert "Invalid token" in await _refused(token)


@pytest.mark.asyncio
async def test_wrong_signature() -> None:
    token = jwt.encode({"sub": _UID, "org_id": _ORG, "sid": _SID, "type": "access"}, "wrong-key", algorithm="HS256")
    assert "Invalid token" in await _refused(token)


@pytest.mark.asyncio
async def test_alg_none_injection() -> None:
    assert "Invalid token" in await _refused("eyJhbGciOiJub25lIn0.eyJzdWIiOiJoYWNrZXIifQ.")


@pytest.mark.asyncio
async def test_refresh_token_is_not_an_access_token() -> None:
    token = create_refresh_token({"sub": _UID, "org_id": _ORG, "sid": _SID})
    assert "access token is required" in await _refused(token)


@pytest.mark.asyncio
async def test_token_without_subject() -> None:
    token = jwt.encode({"exp": 9999999999, "type": "access"}, get_settings().SECRET_KEY, algorithm="HS256")
    assert "missing subject" in await _refused(token)


@pytest.mark.asyncio
async def test_token_without_organization() -> None:
    token = create_access_token({"sub": _UID, "sid": _SID})
    assert "missing organization" in await _refused(token)


@pytest.mark.asyncio
async def test_token_without_session_claim() -> None:
    token = create_access_token({"sub": _UID, "org_id": _ORG, "role": "owner"})
    assert "Session expired" in await _refused(token)


@pytest.mark.asyncio
async def test_non_uuid_claims() -> None:
    token = create_access_token({"sub": "user-123", "org_id": "org-456", "sid": "s-1"})
    assert "Invalid token" in await _refused(token)


@pytest.mark.asyncio
async def test_whitespace_padded_token() -> None:
    token = create_access_token({"sub": _UID, "org_id": _ORG, "sid": _SID})
    assert "Invalid token" in await _refused(f"  {token}  ")
