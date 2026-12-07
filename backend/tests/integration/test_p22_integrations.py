"""P-22 (T-052): per-organization integration connections.

On main every test here fails: the integrations sub-module only reports
whether platform environment variables are set; there is no connect,
disconnect or test route, and nowhere to store an organization's credentials.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import func, select

from app.core.security import create_access_token, hash_password
from app.models.platform import PlatformAuditLog
from app.models.user import User, UserSession
from app.modules.settings.integrations.crypto import decrypt_credentials
from app.modules.settings.integrations.models import IntegrationConnection

BASE = "/api/v1/settings/integrations"
D2D_KEY = "d2d-live-key-0123456789-WXYZ"
INGRAM = {"api_key": "ingram-key-abcdefgh-1234", "api_secret": "ingram-secret-very-private"}


async def _member(db, org, role: str):
    user = User(
        id=uuid.uuid4(),
        org_id=org.id,
        email=f"{role}-{uuid.uuid4().hex[:6]}@{org.slug}.test",
        password_hash=hash_password("not-a-real-password"),
        name=role,
        role=role,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=7))
    db.add(login)
    await db.flush()
    token = create_access_token({"sub": str(user.id), "org_id": str(org.id), "role": role, "sid": str(login.id)})
    await db.commit()
    return {"Authorization": f"Bearer {token}"}


async def _row(db, org_id, provider):
    from app.core.tenant import tenant_bypass

    db.expire_all()
    with tenant_bypass("test: inspect stored connection"):
        return (
            await db.execute(
                select(IntegrationConnection).where(
                    IntegrationConnection.org_id == org_id, IntegrationConnection.provider == provider
                )
            )
        ).scalar_one_or_none()


def _entry(payload, provider):
    return next(i for i in payload["integrations"] if i["id"] == provider)


@pytest.mark.asyncio
async def test_connect_stores_encrypted_and_never_returns_the_secret(client, db_session, org_a):
    org_id = org_a.org_id
    resp = await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": D2D_KEY}}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert D2D_KEY not in resp.text
    body = resp.json()
    assert body["connected"] is True
    assert body["hint"] == "WXYZ"
    assert body["scope"] == "organization"

    row = await _row(db_session, org_id, "d2d")
    assert row is not None
    assert D2D_KEY not in row.credentials_encrypted
    assert decrypt_credentials(row.credentials_encrypted) == {"api_key": D2D_KEY}

    status = await client.get(f"{BASE}/status", headers=org_a.headers)
    assert status.status_code == 200
    assert D2D_KEY not in status.text
    assert "credentials_encrypted" not in status.text
    assert _entry(status.json(), "d2d")["connected"] is True

    count = (
        await db_session.execute(
            select(func.count()).select_from(PlatformAuditLog).where(PlatformAuditLog.action == "integration.connect")
        )
    ).scalar()
    assert count == 1


@pytest.mark.asyncio
async def test_reconnect_replaces_credentials(client, db_session, org_a):
    org_id = org_a.org_id
    await client.put(f"{BASE}/ingram", json={"credentials": INGRAM}, headers=org_a.headers)
    new = {"api_key": "ingram-key-rotated-9876", "api_secret": "rotated-secret-value"}
    resp = await client.put(f"{BASE}/ingram", json={"credentials": new}, headers=org_a.headers)
    assert resp.status_code == 200
    assert "rotated-secret-value" not in resp.text
    row = await _row(db_session, org_id, "ingram")
    assert decrypt_credentials(row.credentials_encrypted) == new


@pytest.mark.asyncio
async def test_disconnect_deletes_the_credentials(client, db_session, org_a):
    org_id = org_a.org_id
    await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": D2D_KEY}}, headers=org_a.headers)
    resp = await client.delete(f"{BASE}/d2d", headers=org_a.headers)
    assert resp.status_code == 204
    assert await _row(db_session, org_id, "d2d") is None
    status = (await client.get(f"{BASE}/status", headers=org_a.headers)).json()
    assert _entry(status, "d2d")["connected"] is False
    assert (await client.delete(f"{BASE}/d2d", headers=org_a.headers)).status_code == 404


@pytest.mark.asyncio
async def test_platform_integrations_stay_read_only(client, org_a):
    status = (await client.get(f"{BASE}/status", headers=org_a.headers)).json()
    stripe = _entry(status, "stripe")
    assert stripe["scope"] == "platform"
    assert "connected" in stripe
    resp = await client.put(f"{BASE}/stripe", json={"credentials": {"api_key": "sk_test_x"}}, headers=org_a.headers)
    assert resp.status_code == 404


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "credentials",
    [
        {},
        {"api_key": ""},
        {"api_key": "ok-key-123456", "extra": "nope"},
        {"api_key": "x" * 600},
        {"api_key": "line\nbreak-123456"},
    ],
)
async def test_bad_credentials_are_rejected(client, org_a, credentials):
    resp = await client.put(f"{BASE}/d2d", json={"credentials": credentials}, headers=org_a.headers)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_two_orgs_cannot_see_or_touch_each_others_connections(client, db_session, org_a, org_b):
    org_a_id = org_a.org_id
    await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": D2D_KEY}}, headers=org_a.headers)

    status_b = await client.get(f"{BASE}/status", headers=org_b.headers)
    assert _entry(status_b.json(), "d2d")["connected"] is False
    assert "WXYZ" not in status_b.text

    assert (await client.delete(f"{BASE}/d2d", headers=org_b.headers)).status_code == 404
    assert (await client.post(f"{BASE}/d2d/test", headers=org_b.headers)).status_code == 404
    assert await _row(db_session, org_a_id, "d2d") is not None

    # Org B connecting its own key does not overwrite org A's.
    await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": "org-b-key-00000000"}}, headers=org_b.headers)
    row_a = await _row(db_session, org_a_id, "d2d")
    assert decrypt_credentials(row_a.credentials_encrypted) == {"api_key": D2D_KEY}


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["editor", "writer", "viewer"])
async def test_only_owner_or_admin_may_manage(client, db_session, org_a, role):
    headers = await _member(db_session, org_a.org, role)
    resp = await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": D2D_KEY}}, headers=headers)
    assert resp.status_code == 403
    assert (await client.delete(f"{BASE}/d2d", headers=headers)).status_code == 403
    assert (await client.post(f"{BASE}/d2d/test", headers=headers)).status_code == 403


@pytest.mark.asyncio
async def test_admin_may_manage(client, db_session, org_a):
    headers = await _member(db_session, org_a.org, "admin")
    resp = await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": D2D_KEY}}, headers=headers)
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_api_keys_cannot_manage_credentials(client, db_session, org_a):
    from app.modules.users import api_keys

    minted = await api_keys.create_api_key(
        db_session, org_id=org_a.org_id, owner_user_id=org_a.user_id, name="k", scopes=["admin"]
    )
    await db_session.commit()
    resp = await client.put(
        f"{BASE}/d2d",
        json={"credentials": {"api_key": D2D_KEY}},
        headers={"Authorization": f"Bearer {minted['key']}"},
    )
    assert resp.status_code == 403


@pytest.mark.asyncio
async def test_connection_test_uses_the_stored_key_and_records_the_result(client, db_session, org_a, monkeypatch):
    from app.modules.analytics import d2d_client

    seen: dict[str, str] = {}

    async def fake_fetch(self):
        seen["key"] = self._api_key
        return [{"title": "A"}, {"title": "B"}]

    monkeypatch.setattr(d2d_client.D2DClient, "fetch_book_list", fake_fetch)
    await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": D2D_KEY}}, headers=org_a.headers)

    resp = await client.post(f"{BASE}/d2d/test", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["supported"] is True
    assert body["ok"] is True
    assert "2 book" in body["message"]
    assert seen["key"] == D2D_KEY
    assert D2D_KEY not in resp.text

    entry = _entry((await client.get(f"{BASE}/status", headers=org_a.headers)).json(), "d2d")
    assert entry["last_test_ok"] is True
    assert entry["last_tested_at"] is not None


@pytest.mark.asyncio
async def test_connection_test_reports_rejected_credentials(client, org_a, monkeypatch):
    from app.modules.analytics import d2d_client

    async def rejected(self):
        raise d2d_client.D2DError("D2D API error: HTTP 401", status_code=401)

    monkeypatch.setattr(d2d_client.D2DClient, "fetch_book_list", rejected)
    await client.put(f"{BASE}/d2d", json={"credentials": {"api_key": D2D_KEY}}, headers=org_a.headers)
    body = (await client.post(f"{BASE}/d2d/test", headers=org_a.headers)).json()
    assert body["ok"] is False
    assert "401" in body["message"]


@pytest.mark.asyncio
async def test_ingram_test_reports_rejected_credentials(client, org_a, monkeypatch):
    from app.modules.analytics import ingram_client

    async def rejected(self, start, end):
        raise ingram_client.IngramSparkError("nope", status_code=403)

    monkeypatch.setattr(ingram_client.IngramSparkClient, "fetch_sales_summary", rejected)
    await client.put(f"{BASE}/ingram", json={"credentials": INGRAM}, headers=org_a.headers)
    body = (await client.post(f"{BASE}/ingram/test", headers=org_a.headers)).json()
    assert body == {**body, "supported": True, "ok": False}
    assert "403" in body["message"]


@pytest.mark.asyncio
async def test_paapi_test_is_honestly_unsupported(client, org_a):
    creds = {"access_key": "AKIAEXAMPLE12345", "secret_key": "very-secret-key-value", "partner_tag": "tag-20"}
    connected = await client.put(f"{BASE}/amazon_paapi", json={"credentials": creds}, headers=org_a.headers)
    assert connected.status_code == 200
    assert "very-secret-key-value" not in connected.text
    body = (await client.post(f"{BASE}/amazon_paapi/test", headers=org_a.headers)).json()
    assert body["supported"] is False
    assert body["ok"] is None


@pytest.mark.asyncio
async def test_test_requires_a_connection(client, org_a):
    # Connecting a different provider does not make d2d testable.
    other = await client.put(f"{BASE}/ingram", json={"credentials": INGRAM}, headers=org_a.headers)
    assert other.status_code == 200
    assert (await client.post(f"{BASE}/d2d/test", headers=org_a.headers)).status_code == 404
    assert (await client.post(f"{BASE}/nope/test", headers=org_a.headers)).status_code == 404


@pytest.mark.asyncio
async def test_get_org_credentials_is_scoped_to_the_org(db_session, org_a, org_b, tenant_ctx):
    from app.modules.settings.integrations import service

    org_a_id, org_b_id, user_a = org_a.org_id, org_b.org_id, org_a.user_id
    with tenant_ctx(org_a_id):
        await service.connect(
            db_session, org_id=org_a_id, user_id=user_a, provider="d2d", credentials={"api_key": D2D_KEY}
        )
        await db_session.commit()
        assert await service.get_org_credentials(db_session, org_a_id, "d2d") == {"api_key": D2D_KEY}
    with tenant_ctx(org_b_id):
        assert await service.get_org_credentials(db_session, org_b_id, "d2d") is None
        # Even naming org A's id explicitly, the tenant guard keeps it out of reach.
        assert await service.get_org_credentials(db_session, org_a_id, "d2d") is None


def test_connect_request_repr_hides_values():
    from app.modules.settings.integrations.schemas import ConnectRequest

    req = ConnectRequest(credentials={"api_key": D2D_KEY})
    assert D2D_KEY not in repr(req)
    assert D2D_KEY not in str(req)


def test_tampered_token_is_refused():
    from app.modules.settings.integrations.crypto import (
        CredentialDecryptionError,
        encrypt_credentials,
    )

    token = encrypt_credentials({"api_key": "k"})
    with pytest.raises(CredentialDecryptionError):
        decrypt_credentials(token[:-4] + "AAAA")
