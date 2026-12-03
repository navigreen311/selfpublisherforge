"""FX-01 unit tests: get_current_user claim checks and the session helpers."""

from __future__ import annotations

import uuid

import pytest
from fastapi import HTTPException
from fastapi.security import HTTPAuthorizationCredentials

from app.core.dependencies import get_current_user
from app.core.security import create_access_token, create_refresh_token
from app.modules.settings.service import _describe_user_agent


def _creds(token: str) -> HTTPAuthorizationCredentials:
    return HTTPAuthorizationCredentials(scheme="Bearer", credentials=token)


class _NoDB:
    """Fails the test if get_current_user reaches the database."""

    async def execute(self, *_a, **_kw):  # pragma: no cover - must not be called
        raise AssertionError("claim checks should reject before any query")


def _claims(**over) -> dict:
    base = {"sub": str(uuid.uuid4()), "org_id": str(uuid.uuid4()), "role": "owner", "sid": str(uuid.uuid4())}
    base.update(over)
    return {k: v for k, v in base.items() if v is not None}


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("token_factory", "detail"),
    [
        (lambda: "garbage.token.value", "Invalid token"),
        (lambda: create_refresh_token(_claims()), "access token is required"),
        (lambda: create_access_token(_claims(sub=None)), "missing subject"),
        (lambda: create_access_token(_claims(org_id=None)), "missing organization"),
        (lambda: create_access_token(_claims(sid=None)), "sign in again"),
        (lambda: create_access_token(_claims(sid="not-a-uuid")), "Invalid token"),
        (lambda: create_access_token({"sub": str(uuid.uuid4()), "purpose": "mfa"}), "missing organization"),
    ],
)
async def test_claim_checks_reject_before_querying(token_factory, detail):
    with pytest.raises(HTTPException) as exc:
        await get_current_user(credentials=_creds(token_factory()), db=_NoDB())  # type: ignore[arg-type]
    assert exc.value.status_code == 401
    assert detail in exc.value.detail


@pytest.mark.asyncio
async def test_unknown_user_is_rejected(db_session):
    token = create_access_token(_claims())
    with pytest.raises(HTTPException) as exc:
        await get_current_user(credentials=_creds(token), db=db_session)
    assert exc.value.status_code == 401
    assert exc.value.detail == "User not found"


@pytest.mark.asyncio
async def test_org_mismatch_and_missing_session(db_session, org_a):
    """A token whose org differs from the user's row, or whose sid has no row."""
    from app.core.security import decode_token

    real = decode_token(org_a.token)
    db = db_session  # org_a was created in this same session

    wrong_org = create_access_token({**real, "org_id": str(uuid.uuid4())})
    with pytest.raises(HTTPException) as exc:
        await get_current_user(credentials=_creds(wrong_org), db=db)
    assert "organization mismatch" in exc.value.detail

    no_session = create_access_token({**real, "sid": str(uuid.uuid4())})
    with pytest.raises(HTTPException) as exc:
        await get_current_user(credentials=_creds(no_session), db=db)
    assert exc.value.detail == "Session has been revoked"

    ok = await get_current_user(credentials=_creds(org_a.token), db=db)
    assert ok["user_id"] == org_a.user_id
    assert ok["org_id"] == org_a.org_id
    assert ok["role"] == "owner"
    assert str(ok["session_id"]) == real["sid"]


@pytest.mark.parametrize(
    ("ua", "expected"),
    [
        (None, ("Unknown", "Unknown", "Unknown")),
        ("", ("Unknown", "Unknown", "Unknown")),
        (
            "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36 Edg/120.0",
            ("Desktop", "Edge", "Windows"),
        ),
        ("Mozilla/5.0 (Macintosh; Intel Mac OS X 14_0) Gecko/20100101 Firefox/121.0", ("Desktop", "Firefox", "macOS")),
        ("Mozilla/5.0 (Linux; Android 14) Chrome/120.0 Mobile Safari/537.36", ("Mobile", "Chrome", "Android")),
        ("Mozilla/5.0 (X11; Linux x86_64) OPR/105.0", ("Desktop", "Opera", "Linux")),
        ("curl/8.4.0", ("Desktop", "Other", "Other")),
    ],
)
def test_describe_user_agent(ua, expected):
    assert _describe_user_agent(ua) == expected
