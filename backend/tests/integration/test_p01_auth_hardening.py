"""P-01 (T-045): 2FA hardening and failed-login recording.

On main: settings disable-2FA took no body at all (any session could strip
MFA), POST /auth/mfa/disable needed only the password, failed logins were not
recorded anywhere, and MFA setup returned an otpauth URI in a field the
frontend used as an <img src>. Each test below fails there.
"""

from __future__ import annotations

import time

import pytest
from sqlalchemy import select

from app.core.security import hash_password
from app.models.platform import PlatformAuditLog
from app.models.user import User
from app.modules.auth.utils import _hotp, generate_totp_secret

PASSWORD = "Correct-Horse-9!"


def _code(secret: str) -> str:
    return _hotp(secret, int(time.time()) // 30)


async def _enable_mfa(db, tenant) -> str:
    secret = generate_totp_secret()
    tenant.user.password_hash = hash_password(PASSWORD)
    tenant.user.email = f"{tenant.org.slug}-owner@example.com"  # the login schema rejects .test
    tenant.user.mfa_secret = secret
    tenant.user.mfa_enabled = True
    await db.commit()
    return secret


async def _audit(db, action: str):
    return (
        (
            await db.execute(
                select(PlatformAuditLog).where(PlatformAuditLog.action == action).order_by(PlatformAuditLog.seq)
            )
        )
        .scalars()
        .all()
    )


# ---------------------------------------------------------------------------
# Disable 2FA needs the password AND a current code (both routes)
# ---------------------------------------------------------------------------

DISABLE_ROUTES = ["/api/v1/settings/security/disable-2fa", "/api/v1/auth/mfa/disable"]


@pytest.mark.asyncio
@pytest.mark.parametrize("route", DISABLE_ROUTES)
async def test_disable_2fa_without_body_is_refused(client, db_session, org_a, route):
    await _enable_mfa(db_session, org_a)
    resp = await client.post(route, headers=org_a.headers)
    assert resp.status_code == 422
    await db_session.refresh(org_a.user)
    assert org_a.user.mfa_enabled is True


# Settings answers 400 (like change-password: a 401 would read as "session
# expired" to the frontend's API client); the auth route keeps its 401.
WRONG_FACTOR_STATUS = {DISABLE_ROUTES[0]: 400, DISABLE_ROUTES[1]: 401}


@pytest.mark.asyncio
@pytest.mark.parametrize("route", DISABLE_ROUTES)
async def test_disable_2fa_wrong_password_is_refused(client, db_session, org_a, route):
    secret = await _enable_mfa(db_session, org_a)
    resp = await client.post(route, json={"password": "wrong-password", "code": _code(secret)}, headers=org_a.headers)
    assert resp.status_code == WRONG_FACTOR_STATUS[route]
    await db_session.refresh(org_a.user)
    assert org_a.user.mfa_enabled is True


@pytest.mark.asyncio
@pytest.mark.parametrize("route", DISABLE_ROUTES)
async def test_disable_2fa_wrong_code_is_refused(client, db_session, org_a, route):
    await _enable_mfa(db_session, org_a)
    resp = await client.post(route, json={"password": PASSWORD, "code": "000000"}, headers=org_a.headers)
    assert resp.status_code == WRONG_FACTOR_STATUS[route]
    await db_session.refresh(org_a.user)
    assert org_a.user.mfa_enabled is True


@pytest.mark.asyncio
@pytest.mark.parametrize("route", DISABLE_ROUTES)
async def test_disable_2fa_with_password_and_code_works_and_is_audited(client, db_session, org_a, route):
    secret = await _enable_mfa(db_session, org_a)
    resp = await client.post(route, json={"password": PASSWORD, "code": _code(secret)}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    await db_session.refresh(org_a.user)
    assert org_a.user.mfa_enabled is False
    assert org_a.user.mfa_secret is None
    rows = await _audit(db_session, "auth.mfa_disabled")
    assert [r.actor_user_id for r in rows] == [org_a.user_id]


@pytest.mark.asyncio
async def test_settings_enable_2fa_returns_otpauth_uri(client, org_a):
    resp = await client.post("/api/v1/settings/security/enable-2fa", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["otpauth_uri"].startswith("otpauth://totp/")
    assert f"secret={body['secret']}" in body["otpauth_uri"]


@pytest.mark.asyncio
async def test_auth_mfa_setup_returns_otpauth_uri(client, org_a):
    resp = await client.post("/api/v1/auth/mfa/setup", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["otpauth_uri"].startswith("otpauth://totp/")


# ---------------------------------------------------------------------------
# Failed logins: counted on the user, audited, shown in login history
# ---------------------------------------------------------------------------


async def _make_login_user(db, org, email="login-a@example.com") -> User:
    import uuid

    user = User(
        id=uuid.uuid4(),
        org_id=org.id,
        email=email,
        password_hash=hash_password(PASSWORD),
        name="Login User",
        role="writer",
        is_active=True,
    )
    db.add(user)
    await db.commit()
    return user


@pytest.mark.asyncio
async def test_failed_login_is_recorded_and_audited(client, db_session, org_a):
    user = await _make_login_user(db_session, org_a.org)

    for _ in range(2):
        bad = await client.post("/api/v1/auth/login", json={"email": user.email, "password": "Wrong-pass-1!"})
        assert bad.status_code == 401

    await db_session.refresh(user)
    assert user.failed_login_count == 2
    assert user.last_failed_login_at is not None

    rows = await _audit(db_session, "auth.login_failed")
    assert len(rows) == 2
    assert all(r.actor_user_id == user.id and r.org_id == org_a.org_id for r in rows)
    assert rows[-1].metadata_["reason"] == "bad_password"
    assert rows[-1].metadata_["failed_login_count"] == 2
    assert "Wrong-pass-1!" not in str([r.metadata_ for r in rows])

    ok = await client.post("/api/v1/auth/login", json={"email": user.email, "password": PASSWORD})
    assert ok.status_code == 200, ok.text
    await db_session.refresh(user)
    assert user.failed_login_count == 0
    assert user.last_failed_login_at is not None  # the last failure stays on record


@pytest.mark.asyncio
async def test_failed_login_for_unknown_email_is_audited_without_the_address(client, db_session, org_a):
    resp = await client.post("/api/v1/auth/login", json={"email": "nobody@example.com", "password": "Whatever-1!"})
    assert resp.status_code == 401
    rows = await _audit(db_session, "auth.login_failed")
    assert len(rows) == 1
    assert rows[0].actor_user_id is None
    assert rows[0].metadata_["reason"] == "unknown_email"
    assert "nobody@example.com" not in str(rows[0].metadata_)
    assert len(rows[0].metadata_["email_sha256"]) == 64


@pytest.mark.asyncio
async def test_wrong_mfa_code_counts_as_failed_login(client, db_session, org_a):
    secret = await _enable_mfa(db_session, org_a)
    assert secret
    resp = await client.post(
        "/api/v1/auth/login", json={"email": org_a.user.email, "password": PASSWORD, "mfa_code": "000000"}
    )
    assert resp.status_code == 401
    await db_session.refresh(org_a.user)
    assert org_a.user.failed_login_count == 1
    rows = await _audit(db_session, "auth.login_failed")
    assert rows[-1].metadata_["reason"] == "bad_mfa_code"


@pytest.mark.asyncio
async def test_login_history_lists_failed_attempts(client, db_session, org_a):
    org_a.user.password_hash = hash_password(PASSWORD)
    org_a.user.email = "history-owner@example.com"  # the login schema rejects .test
    await db_session.commit()
    bad = await client.post(
        "/api/v1/auth/login",
        json={"email": org_a.user.email, "password": "Wrong-pass-1!"},
        headers={"User-Agent": "Mozilla/5.0 (Windows NT 10.0) Firefox/130.0"},
    )
    assert bad.status_code == 401

    history = await client.get("/api/v1/settings/security/login-history", headers=org_a.headers)
    assert history.status_code == 200, history.text
    failures = [h for h in history.json() if h["success"] is False]
    assert len(failures) == 1
    assert failures[0]["browser"] == "Firefox"
