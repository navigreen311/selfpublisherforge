"""FX-01: token type, user state and session revocation are enforced.

Every test here goes through the real HTTP stack and the real auth service:
tokens come from /auth/register or /auth/login, never minted by hand (except
where the point is a hand-minted token). Each one failed on main @ 86bd113,
where get_current_user only checked the signature.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import delete, select, update

from app.core.security import create_access_token, decode_token
from app.models.user import ApiKey, User, UserRole, UserSession
from app.modules.auth.utils import verify_totp

API = "/api/v1"
PASSWORD = "Str0ng!Passw0rd"
UA_DESKTOP = "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 Chrome/120.0 Safari/537.36"
UA_PHONE = "Mozilla/5.0 (iPhone; CPU iPhone OS 17_0 like Mac OS X) AppleWebKit/605.1.15 Mobile/15E148 Safari/604.1"


@pytest.fixture(autouse=True)
def _no_outbound_email(monkeypatch):
    """Registration sends a verification email; keep it off the network."""
    monkeypatch.setattr("app.modules.auth.router.send_transactional_email", lambda **_kw: None)


def _bearer(token: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {token}"}


async def _register(client, email: str | None = None) -> dict:
    email = email or f"fx01-{uuid.uuid4().hex[:10]}@fx01mail.com"
    resp = await client.post(
        f"{API}/auth/register",
        json={"email": email, "password": PASSWORD, "name": "FX01 User", "org_name": "FX01 Org"},
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    body["email"] = email
    return body


async def _login(client, email: str, user_agent: str = UA_DESKTOP) -> dict:
    resp = await client.post(
        f"{API}/auth/login",
        json={"email": email, "password": PASSWORD},
        headers={"User-Agent": user_agent},
    )
    assert resp.status_code == 200, resp.text
    return resp.json()["tokens"]


async def _set_user(db_session, email: str, **values) -> None:
    await db_session.execute(update(User).where(User.email == email).values(**values))
    await db_session.commit()


# ---------------------------------------------------------------------------
# Fix 2 — get_current_user
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_refresh_token_is_rejected_as_access_token(client):
    reg = await _register(client)
    tokens = reg["tokens"]

    ok = await client.get(f"{API}/users/me", headers=_bearer(tokens["access_token"]))
    assert ok.status_code == 200

    resp = await client.get(f"{API}/users/me", headers=_bearer(tokens["refresh_token"]))
    assert resp.status_code == 401
    assert "access token" in resp.text


@pytest.mark.asyncio
async def test_inactive_user_is_rejected(client, db_session):
    reg = await _register(client)
    await _set_user(db_session, reg["email"], is_active=False)

    resp = await client.get(f"{API}/users/me", headers=_bearer(reg["tokens"]["access_token"]))
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_soft_deleted_user_is_rejected(client, db_session):
    reg = await _register(client)
    await _set_user(db_session, reg["email"], deleted_at=datetime.now(UTC))

    resp = await client.get(f"{API}/users/me", headers=_bearer(reg["tokens"]["access_token"]))
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_hard_deleted_user_is_rejected(client, db_session):
    reg = await _register(client)
    user_id = uuid.UUID(reg["user"]["id"])
    await db_session.execute(delete(UserSession).where(UserSession.user_id == user_id))
    await db_session.execute(delete(User).where(User.id == user_id))
    await db_session.commit()

    # A projects endpoint, which (unlike /users/me) never reads the user row itself.
    resp = await client.get(f"{API}/projects/", headers=_bearer(reg["tokens"]["access_token"]))
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_token_without_sid_is_rejected(client):
    """Tokens minted before session binding (no `sid`) force a re-login."""
    reg = await _register(client)
    claims = decode_token(reg["tokens"]["access_token"])
    legacy = create_access_token({"sub": claims["sub"], "org_id": claims["org_id"], "role": claims["role"]})

    resp = await client.get(f"{API}/users/me", headers=_bearer(legacy))
    assert resp.status_code == 401
    assert "sign in again" in resp.text


@pytest.mark.asyncio
async def test_sid_of_another_users_session_is_rejected(client):
    """A token cannot borrow a live session that belongs to someone else."""
    a = await _register(client)
    b = await _register(client)
    a_claims = decode_token(a["tokens"]["access_token"])
    b_sid = decode_token(b["tokens"]["access_token"])["sid"]
    forged = create_access_token({**{k: a_claims[k] for k in ("sub", "org_id", "role")}, "sid": b_sid})

    resp = await client.get(f"{API}/users/me", headers=_bearer(forged))
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_role_is_read_from_the_database(client, db_session):
    """A demotion applies on the next request, not when the token expires."""
    reg = await _register(client)  # registers as owner
    token = reg["tokens"]["access_token"]
    assert decode_token(token)["role"] == "owner"

    ok = await client.get(f"{API}/settings/organization", headers=_bearer(token))
    assert ok.status_code == 200

    await _set_user(db_session, reg["email"], role=UserRole.VIEWER)
    resp = await client.get(f"{API}/settings/organization", headers=_bearer(token))
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Fix 7 — session revocation
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_logout_revokes_access_and_refresh(client, db_session):
    reg = await _register(client)
    tokens = reg["tokens"]

    resp = await client.post(f"{API}/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    assert resp.status_code == 200

    assert (await client.get(f"{API}/users/me", headers=_bearer(tokens["access_token"]))).status_code == 401
    refreshed = await client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert refreshed.status_code == 401

    # Revoked, not deleted: it still shows in the login history.
    sid = uuid.UUID(decode_token(tokens["access_token"])["sid"])
    row = (await db_session.execute(select(UserSession).where(UserSession.id == sid))).scalar_one()
    assert row.revoked_at is not None


@pytest.mark.asyncio
async def test_revoked_session_rejects_access_and_refresh(client):
    reg = await _register(client)
    phone = await _login(client, reg["email"], UA_PHONE)
    desk = reg["tokens"]
    phone_sid = decode_token(phone["access_token"])["sid"]

    resp = await client.delete(f"{API}/settings/security/sessions/{phone_sid}", headers=_bearer(desk["access_token"]))
    assert resp.status_code == 200

    assert (await client.get(f"{API}/users/me", headers=_bearer(phone["access_token"]))).status_code == 401
    refreshed = await client.post(f"{API}/auth/refresh", json={"refresh_token": phone["refresh_token"]})
    assert refreshed.status_code == 401
    # The session that did the revoking is untouched.
    assert (await client.get(f"{API}/users/me", headers=_bearer(desk["access_token"]))).status_code == 200


@pytest.mark.asyncio
async def test_revoke_session_of_another_user_is_404(client):
    a = await _register(client)
    b = await _register(client)
    b_sid = decode_token(b["tokens"]["access_token"])["sid"]

    resp = await client.delete(
        f"{API}/settings/security/sessions/{b_sid}", headers=_bearer(a["tokens"]["access_token"])
    )
    assert resp.status_code == 404
    assert (await client.get(f"{API}/users/me", headers=_bearer(b["tokens"]["access_token"]))).status_code == 200


@pytest.mark.asyncio
async def test_revoke_all_keeps_current_session_only(client):
    reg = await _register(client)
    current = reg["tokens"]
    other1 = await _login(client, reg["email"])
    other2 = await _login(client, reg["email"], UA_PHONE)

    resp = await client.delete(f"{API}/settings/security/sessions", headers=_bearer(current["access_token"]))
    assert resp.status_code == 200
    assert resp.json()["revoked"] == 2

    assert (await client.get(f"{API}/users/me", headers=_bearer(current["access_token"]))).status_code == 200
    for other in (other1, other2):
        assert (await client.get(f"{API}/users/me", headers=_bearer(other["access_token"]))).status_code == 401
        refreshed = await client.post(f"{API}/auth/refresh", json={"refresh_token": other["refresh_token"]})
        assert refreshed.status_code == 401


@pytest.mark.asyncio
async def test_refresh_keeps_sid_and_rotates(client):
    reg = await _register(client)
    tokens = reg["tokens"]
    sid = decode_token(tokens["access_token"])["sid"]

    resp = await client.post(f"{API}/auth/refresh", json={"refresh_token": tokens["refresh_token"]})
    assert resp.status_code == 200
    new = resp.json()
    assert decode_token(new["access_token"])["sid"] == sid
    assert decode_token(new["refresh_token"])["sid"] == sid
    assert (await client.get(f"{API}/users/me", headers=_bearer(new["access_token"]))).status_code == 200


@pytest.mark.asyncio
async def test_reused_refresh_token_revokes_the_session(client):
    """A rotated-out refresh token being replayed means it leaked."""
    reg = await _register(client)
    old = reg["tokens"]
    new = (await client.post(f"{API}/auth/refresh", json={"refresh_token": old["refresh_token"]})).json()

    replay = await client.post(f"{API}/auth/refresh", json={"refresh_token": old["refresh_token"]})
    assert replay.status_code == 401
    # The legitimate holder's tokens die with the session.
    assert (await client.get(f"{API}/users/me", headers=_bearer(new["access_token"]))).status_code == 401
    again = await client.post(f"{API}/auth/refresh", json={"refresh_token": new["refresh_token"]})
    assert again.status_code == 401


@pytest.mark.asyncio
async def test_refresh_refused_for_inactive_user(client, db_session):
    reg = await _register(client)
    await _set_user(db_session, reg["email"], is_active=False)

    resp = await client.post(f"{API}/auth/refresh", json={"refresh_token": reg["tokens"]["refresh_token"]})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_login_refused_for_inactive_user(client, db_session):
    reg = await _register(client)
    await _set_user(db_session, reg["email"], is_active=False)

    resp = await client.post(f"{API}/auth/login", json={"email": reg["email"], "password": PASSWORD})
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_change_password_revokes_other_sessions(client):
    reg = await _register(client)
    current = reg["tokens"]
    other = await _login(client, reg["email"], UA_PHONE)

    resp = await client.post(
        f"{API}/settings/security/change-password",
        json={"current_password": PASSWORD, "new_password": "An0ther!Passw0rd"},
        headers=_bearer(current["access_token"]),
    )
    assert resp.status_code == 200
    assert (await client.get(f"{API}/users/me", headers=_bearer(current["access_token"]))).status_code == 200
    assert (await client.get(f"{API}/users/me", headers=_bearer(other["access_token"]))).status_code == 401


# ---------------------------------------------------------------------------
# Settings: real rows instead of mocks
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_settings_sessions_lists_real_rows(client):
    reg = await _register(client)
    current = reg["tokens"]
    phone = await _login(client, reg["email"], UA_PHONE)
    current_sid = decode_token(current["access_token"])["sid"]
    phone_sid = decode_token(phone["access_token"])["sid"]

    resp = await client.get(f"{API}/settings/security/sessions", headers=_bearer(current["access_token"]))
    assert resp.status_code == 200
    rows = {r["id"]: r for r in resp.json()}
    assert set(rows) == {current_sid, phone_sid}
    assert rows[current_sid]["is_current"] is True
    assert rows[phone_sid]["is_current"] is False
    assert rows[phone_sid]["device"] == "Mobile"
    assert rows[phone_sid]["os"] == "iOS"
    assert rows[phone_sid]["browser"] == "Safari"
    # The old mock always answered "San Francisco, CA".
    assert all(r["location"] == "Unknown" for r in rows.values())

    # Revoked sessions drop out of the list.
    await client.delete(f"{API}/settings/security/sessions/{phone_sid}", headers=_bearer(current["access_token"]))
    resp = await client.get(f"{API}/settings/security/sessions", headers=_bearer(current["access_token"]))
    assert [r["id"] for r in resp.json()] == [current_sid]


@pytest.mark.asyncio
async def test_login_history_lists_real_logins(client):
    reg = await _register(client)
    phone = await _login(client, reg["email"], UA_PHONE)
    await client.post(f"{API}/auth/logout", json={"refresh_token": phone["refresh_token"]})

    resp = await client.get(f"{API}/settings/security/login-history", headers=_bearer(reg["tokens"]["access_token"]))
    assert resp.status_code == 200
    ids = {r["id"] for r in resp.json()}
    # Both logins, including the one since logged out.
    assert ids == {decode_token(reg["tokens"]["access_token"])["sid"], decode_token(phone["access_token"])["sid"]}


@pytest.mark.asyncio
async def test_enable_2fa_issues_a_real_totp_secret_and_does_not_enable_yet(client, db_session):
    import time

    from app.modules.auth.utils import _hotp

    reg = await _register(client)
    resp = await client.post(f"{API}/settings/security/enable-2fa", headers=_bearer(reg["tokens"]["access_token"]))
    assert resp.status_code == 200
    body = resp.json()
    # A code computed from the secret verifies: it is a real base32 TOTP key
    # (the old mock was token_urlsafe, which no authenticator can use).
    assert verify_totp(body["secret"], _hotp(body["secret"], int(time.time()) // 30))
    assert len(body["backup_codes"]) > 0

    user = (await db_session.execute(select(User).where(User.email == reg["email"]))).scalar_one()
    await db_session.refresh(user)
    # Enabling before the user has proven a code would lock them out of login.
    assert user.mfa_enabled is False
    assert user.mfa_secret == body["secret"]


# ---------------------------------------------------------------------------
# D-3: WRITE_ROLES vs personal endpoints
# ---------------------------------------------------------------------------


async def _user_with_role(client, db_session, role: UserRole) -> str:
    reg = await _register(client)
    await _set_user(db_session, reg["email"], role=role)
    # Log in again so the token's role claim agrees with the row.
    return (await _login(client, reg["email"]))["access_token"]


@pytest.mark.asyncio
async def test_write_roles_endpoint_viewer_403_writer_200(client, db_session):
    viewer = await _user_with_role(client, db_session, UserRole.VIEWER)
    writer = await _user_with_role(client, db_session, UserRole.WRITER)

    for path in ("/settings/organization", "/settings/integrations/status"):
        assert (await client.get(f"{API}{path}", headers=_bearer(viewer))).status_code == 403, path
        assert (await client.get(f"{API}{path}", headers=_bearer(writer))).status_code == 200, path


@pytest.mark.asyncio
async def test_personal_settings_endpoints_open_to_viewer(client, db_session):
    viewer = await _user_with_role(client, db_session, UserRole.VIEWER)

    for path in ("/settings/security/sessions", "/settings/security/login-history", "/settings/notifications"):
        assert (await client.get(f"{API}{path}", headers=_bearer(viewer))).status_code == 200, path


# ---------------------------------------------------------------------------
# Settings API keys are scoped to the caller's org
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_api_key_delete_and_regenerate_are_org_scoped(client, db_session):
    a = await _register(client)
    b = await _register(client)
    a_user = uuid.UUID(a["user"]["id"])
    key = ApiKey(
        id=uuid.uuid4(),
        org_id=uuid.UUID(a["user"]["org_id"]),
        created_by=a_user,
        key_hash=f"hash-{uuid.uuid4().hex}",
        prefix="spf_test",
        name="Org A key",
        is_active=True,
        expires_at=datetime.now(UTC) + timedelta(days=30),
    )
    db_session.add(key)
    await db_session.commit()

    b_token = b["tokens"]["access_token"]
    assert (
        await client.post(f"{API}/settings/api-keys/{key.id}/regenerate", headers=_bearer(b_token))
    ).status_code == 404
    assert (await client.delete(f"{API}/settings/api-keys/{key.id}", headers=_bearer(b_token))).status_code == 404

    a_token = a["tokens"]["access_token"]
    assert (await client.delete(f"{API}/settings/api-keys/{key.id}", headers=_bearer(a_token))).status_code == 200
