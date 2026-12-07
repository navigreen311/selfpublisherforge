"""P-01 (T-046): API-key authentication, one key implementation.

``Authorization: Bearer spf_<key>`` authenticates as the key's owner, in the
key's organization, with the owner's current role capped by the key's scopes.

On main every test here fails: get_current_user only decoded JWTs, so no key
ever authenticated (the settings implementation even stored keys as bcrypt,
which cannot be looked up), and nothing was audited.
"""

from __future__ import annotations

import hashlib
import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.security import create_access_token, hash_password
from app.core.tenant import tenant_context
from app.models.platform import PlatformAuditLog
from app.models.user import ApiKey, User, UserSession
from app.modules.users import api_keys


def _bearer(key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {key}"}


async def _audit_count(db, action: str, target_id) -> int:
    return (
        await db.execute(
            select(func.count())
            .select_from(PlatformAuditLog)
            .where(PlatformAuditLog.action == action, PlatformAuditLog.target_id == str(target_id))
        )
    ).scalar()


async def _member(db, org, role: str, email: str):
    """A user of ``org`` with ``role`` and a live session token."""
    import uuid

    user = User(
        id=uuid.uuid4(),
        org_id=org.id,
        email=email,
        password_hash=hash_password("not-a-real-password"),
        name=email,
        role=role,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=7))
    db.add(login)
    await db.flush()
    token = create_access_token({"sub": str(user.id), "org_id": str(org.id), "role": role, "sid": str(login.id)})
    return user, {"Authorization": f"Bearer {token}"}


async def _mint(client, headers, *, name="k", permissions=("admin",), expires_in_days=None) -> dict:
    body = {"name": name, "permissions": list(permissions)}
    if expires_in_days:
        body["expires_in_days"] = expires_in_days
    resp = await client.post("/api/v1/settings/api-keys", json=body, headers=headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# create -> authenticate -> org context -> revoke
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_key_lifecycle_create_authenticate_org_scope_revoke(client, db_session, org_a, org_b):
    # Org B has a project; org A will try to reach it with its key.
    b_project = await client.post("/api/v1/projects/", json={"title": "B secret"}, headers=org_b.headers)
    assert b_project.status_code == 201, b_project.text
    b_project_id = b_project.json()["id"]

    created = await _mint(client, org_a.headers, name="CI", permissions=["admin"])
    raw = created["key"]
    assert raw.startswith("spf_")
    assert created["key_prefix"] == raw[:12]

    # Stored as a SHA-256 lookup hash, never the key, never bcrypt.
    with tenant_context(org_a.org_id):  # api_keys is a tenant table (Q-01)
        row = (await db_session.execute(select(ApiKey).where(ApiKey.id == uuid.UUID(created["id"])))).scalar_one()
    assert row.key_hash == hashlib.sha256(raw.encode()).hexdigest()
    assert row.org_id == org_a.org_id
    assert row.created_by == org_a.user_id
    assert await _audit_count(db_session, "api_key.created", created["id"]) == 1

    # It authenticates, as its owner.
    me = await client.get("/api/v1/users/me", headers=_bearer(raw))
    assert me.status_code == 200, me.text
    assert me.json()["id"] == str(org_a.user_id)
    await db_session.refresh(row)
    assert row.last_used_at is not None

    # The tenant guard runs in the key owner's org: own rows yes, org B's no.
    own = await client.post("/api/v1/projects/", json={"title": "A via key"}, headers=_bearer(raw))
    assert own.status_code == 201, own.text
    assert (await client.get(f"/api/v1/projects/{own.json()['id']}", headers=_bearer(raw))).status_code == 200
    cross = await client.get(f"/api/v1/projects/{b_project_id}", headers=_bearer(raw))
    assert cross.status_code == 404
    listed = await client.get("/api/v1/projects/", headers=_bearer(raw))
    assert listed.status_code == 200
    assert "B secret" not in listed.text

    # Revoke -> 401 at once, and audited.
    revoked = await client.delete(f"/api/v1/settings/api-keys/{created['id']}", headers=org_a.headers)
    assert revoked.status_code == 200, revoked.text
    assert await _audit_count(db_session, "api_key.revoked", created["id"]) == 1
    after = await client.get("/api/v1/users/me", headers=_bearer(raw))
    assert after.status_code == 401


@pytest.mark.asyncio
async def test_unknown_or_malformed_key_is_401(client, org_a):
    assert (await client.get("/api/v1/users/me", headers=_bearer("spf_" + "x" * 43))).status_code == 401
    assert (await client.get("/api/v1/users/me", headers=_bearer("spf_"))).status_code == 401


@pytest.mark.asyncio
async def test_other_org_cannot_revoke_or_regenerate_my_key(client, org_a, org_b):
    created = await _mint(client, org_a.headers)
    assert (await client.delete(f"/api/v1/settings/api-keys/{created['id']}", headers=org_b.headers)).status_code == 404
    regen = await client.post(f"/api/v1/settings/api-keys/{created['id']}/regenerate", headers=org_b.headers)
    assert regen.status_code == 404
    listed = await client.get("/api/v1/settings/api-keys", headers=org_b.headers)
    assert listed.json() == []
    assert (await client.get("/api/v1/users/me", headers=_bearer(created["key"]))).status_code == 200


@pytest.mark.asyncio
async def test_regenerate_replaces_the_secret(client, db_session, org_a):
    created = await _mint(client, org_a.headers)
    regen = await client.post(f"/api/v1/settings/api-keys/{created['id']}/regenerate", headers=org_a.headers)
    assert regen.status_code == 200, regen.text
    new_key = regen.json()["key"]
    assert new_key != created["key"]
    assert (await client.get("/api/v1/users/me", headers=_bearer(created["key"]))).status_code == 401
    assert (await client.get("/api/v1/users/me", headers=_bearer(new_key))).status_code == 200
    assert await _audit_count(db_session, "api_key.regenerated", created["id"]) == 1


# ---------------------------------------------------------------------------
# Keys never exceed the owner's role
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_key_of_viewer_owner_cannot_write(client, db_session, org_a):
    viewer, _viewer_headers = await _member(db_session, org_a.org, "viewer", "viewer@org-a.test")
    # Viewers cannot mint keys through the API; a key they own (e.g. minted
    # before a demotion) still acts only as a viewer, even with "admin" scope.
    minted = await api_keys.create_api_key(
        db_session, org_id=org_a.org_id, owner_user_id=viewer.id, name="viewer key", scopes=["admin"]
    )
    await db_session.commit()

    read = await client.get("/api/v1/projects/", headers=_bearer(minted["key"]))
    assert read.status_code == 200
    write = await client.post("/api/v1/projects/", json={"title": "nope"}, headers=_bearer(minted["key"]))
    assert write.status_code == 403


@pytest.mark.asyncio
async def test_demoting_the_owner_demotes_the_key(client, db_session, org_a):
    editor, editor_headers = await _member(db_session, org_a.org, "editor", "editor@org-a.test")
    minted = await api_keys.create_api_key(
        db_session, org_id=org_a.org_id, owner_user_id=editor.id, name="editor key", scopes=["write"]
    )
    await db_session.commit()
    ok = await client.post("/api/v1/projects/", json={"title": "as editor"}, headers=_bearer(minted["key"]))
    assert ok.status_code == 201, ok.text

    editor.role = "viewer"
    await db_session.commit()
    denied = await client.post("/api/v1/projects/", json={"title": "as viewer"}, headers=_bearer(minted["key"]))
    assert denied.status_code == 403


@pytest.mark.asyncio
async def test_read_scope_caps_an_owner_key_at_viewer(client, org_a):
    created = await _mint(client, org_a.headers, permissions=["read"])
    assert (await client.get("/api/v1/projects/", headers=_bearer(created["key"]))).status_code == 200
    write = await client.post("/api/v1/projects/", json={"title": "x"}, headers=_bearer(created["key"]))
    assert write.status_code == 403


@pytest.mark.parametrize(
    ("owner_role", "scopes", "expected"),
    [
        ("owner", ["admin"], "owner"),
        ("owner", ["write"], "editor"),
        ("owner", ["read"], "viewer"),
        ("owner", [], "viewer"),
        ("owner", ["bogus"], "viewer"),
        ("writer", ["write"], "writer"),
        ("viewer", ["admin"], "viewer"),
        ("admin", ["read", "admin"], "admin"),
    ],
)
def test_effective_role_never_exceeds_owner_or_scope(owner_role, scopes, expected):
    assert api_keys.effective_role(owner_role, scopes) == expected


# ---------------------------------------------------------------------------
# Expiry, owner state, and what a key may not do
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_expired_key_is_401(client, db_session, org_a):
    created = await _mint(client, org_a.headers, expires_in_days=1)
    with tenant_context(org_a.org_id):  # api_keys is a tenant table (Q-01)
        row = (await db_session.execute(select(ApiKey).where(ApiKey.id == uuid.UUID(created["id"])))).scalar_one()
    row.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()
    resp = await client.get("/api/v1/users/me", headers=_bearer(created["key"]))
    assert resp.status_code == 401
    assert "expired" in resp.text.lower()


@pytest.mark.asyncio
async def test_key_of_deactivated_owner_is_401(client, db_session, org_a):
    created = await _mint(client, org_a.headers)
    org_a.user.is_active = False
    await db_session.commit()
    assert (await client.get("/api/v1/users/me", headers=_bearer(created["key"]))).status_code == 401


@pytest.mark.asyncio
async def test_key_cannot_mint_keys_change_password_or_touch_mfa(client, org_a):
    created = await _mint(client, org_a.headers, permissions=["admin"])
    key = _bearer(created["key"])
    assert (await client.post("/api/v1/settings/api-keys", json={"name": "child"}, headers=key)).status_code == 403
    assert (await client.get("/api/v1/settings/api-keys", headers=key)).status_code == 403
    assert (
        await client.post(f"/api/v1/orgs/{org_a.org_id}/api-keys", json={"name": "child"}, headers=key)
    ).status_code == 403
    pw = await client.post(
        "/api/v1/settings/security/change-password",
        json={"current_password": "x", "new_password": "y" * 12},
        headers=key,
    )
    assert pw.status_code == 403
    assert (await client.post("/api/v1/auth/mfa/setup", headers=key)).status_code == 403


@pytest.mark.asyncio
async def test_users_route_surface_uses_the_same_implementation(client, db_session, org_a):
    """POST /orgs/{org}/api-keys (the UI's ApiKeyTable) mints a working spf_ key."""
    resp = await client.post(
        f"/api/v1/orgs/{org_a.org_id}/api-keys",
        json={"name": "from users route", "scopes": ["read"], "expires_in_days": 30},
        headers=org_a.headers,
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["key"].startswith("spf_")
    assert body["expires_at"] is not None
    assert (await client.get("/api/v1/users/me", headers=_bearer(body["key"]))).status_code == 200

    listed = await client.get("/api/v1/settings/api-keys", headers=org_a.headers)
    assert [k["id"] for k in listed.json()] == [body["id"]]

    gone = await client.delete(f"/api/v1/orgs/{org_a.org_id}/api-keys/{body['id']}", headers=org_a.headers)
    assert gone.status_code == 200
    assert await _audit_count(db_session, "api_key.revoked", body["id"]) == 1
    assert (await client.get("/api/v1/users/me", headers=_bearer(body["key"]))).status_code == 401


@pytest.mark.asyncio
async def test_legacy_bcrypt_key_never_authenticates(client, db_session, org_a):
    """The old settings implementation's keys (bcrypt) cannot be looked up; migration 027 retires them."""
    raw = "spf_legacy_" + "z" * 30
    db_session.add(
        ApiKey(
            org_id=org_a.org_id,
            created_by=org_a.user_id,
            key_hash=hash_password(raw),
            prefix=raw[:12],
            name="legacy",
            scopes=["read"],
            is_active=True,
        )
    )
    await db_session.commit()
    assert (await client.get("/api/v1/users/me", headers=_bearer(raw))).status_code == 401
