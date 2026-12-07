"""P-04: real invitations, member removal that revokes access, team management.

Every test here fails on main da8ab1f: there the team router had no routes
(``/api/v1/team/*`` answered 404), ``create_invitation`` persisted nothing,
there was no accept endpoint, and ``remove_member`` only logged.
"""

from __future__ import annotations

import re
import uuid
from datetime import UTC, datetime, timedelta
from typing import Any

import pytest
import pytest_asyncio
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.security import create_access_token, hash_password
from app.core.tenant import tenant_bypass
from app.models.platform import PlatformAuditLog
from app.models.user import ApiKey, User, UserRole, UserSession
from app.modules.organization.service import hash_invitation_token
from app.modules.team.models import TeamInvitation

API = get_settings().API_V1_PREFIX
TEAM = f"{API}/team"
PASSWORD = "Str0ng!Passw0rd"


# ---------------------------------------------------------------------------
# Helpers and fixtures
# ---------------------------------------------------------------------------


class _Member:
    def __init__(self, user: User, token: str) -> None:
        self.user = user
        self.token = token

    @property
    def headers(self) -> dict[str, str]:
        return {"Authorization": f"Bearer {self.token}"}


async def _member(db: AsyncSession, org_id: uuid.UUID, role: UserRole, email: str | None = None) -> _Member:
    user = User(
        id=uuid.uuid4(),
        org_id=org_id,
        email=email or f"{role.value}-{uuid.uuid4().hex[:6]}@example.com",
        password_hash=hash_password(PASSWORD),
        name=f"{role.value.title()} Person",
        role=role,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=7))
    db.add(login)
    await db.commit()
    token = create_access_token({"sub": str(user.id), "org_id": str(org_id), "role": role.value, "sid": str(login.id)})
    return _Member(user, token)


class _Outbox:
    """Mock SendGrid transport: captures what would have been sent."""

    def __init__(self) -> None:
        self.sent: list[dict[str, Any]] = []

    def token_for(self, email: str) -> str:
        msgs = [m for m in self.sent if m["to"] == email]
        assert msgs, f"no email to {email}"
        match = re.search(r"#token=([A-Za-z0-9_\-]+)", msgs[-1]["html"])
        assert match, "invite link missing from email"
        return match.group(1)


@pytest.fixture
def outbox(monkeypatch: pytest.MonkeyPatch) -> _Outbox:
    box = _Outbox()

    class _Response:
        status_code = 202

    class _FakeClient:
        def __init__(self, api_key: str) -> None:
            assert api_key == "SG.test-key"

        def send(self, message: Any) -> _Response:
            body = message.get()
            box.sent.append(
                {
                    "to": body["personalizations"][0]["to"][0]["email"],
                    "subject": body["subject"],
                    "html": body["content"][0]["value"],
                }
            )
            return _Response()

    monkeypatch.setattr(get_settings(), "SENDGRID_API_KEY", "SG.test-key")
    monkeypatch.setattr("app.modules.notifications.email.SendGridAPIClient", _FakeClient)
    return box


@pytest_asyncio.fixture
async def team(db_session: AsyncSession, org_a):
    """Org A with an owner (from org_a) plus an admin, an editor, a writer and a viewer."""
    org_id = org_a.org_id
    return {
        "owner": _Member(org_a.user, org_a.token),
        "admin": await _member(db_session, org_id, UserRole.ADMIN),
        "editor": await _member(db_session, org_id, UserRole.EDITOR),
        "writer": await _member(db_session, org_id, UserRole.WRITER),
        "viewer": await _member(db_session, org_id, UserRole.VIEWER),
    }


async def _invite(client: AsyncClient, member: _Member, email: str, role: str = "writer") -> dict[str, Any]:
    resp = await client.post(f"{TEAM}/invitations", json={"email": email, "role": role}, headers=member.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _invitation(db: AsyncSession, invitation_id: str) -> TeamInvitation:
    stmt = select(TeamInvitation).where(TeamInvitation.id == uuid.UUID(invitation_id))
    with tenant_bypass("test reads invitation"):
        return (await db.execute(stmt.execution_options(populate_existing=True))).scalar_one()


async def _user(db: AsyncSession, user_id: uuid.UUID) -> User:
    stmt = select(User).where(User.id == user_id).execution_options(populate_existing=True)
    return (await db.execute(stmt)).scalar_one()


async def _audit_actions(db: AsyncSession) -> list[str]:
    return list((await db.execute(select(PlatformAuditLog.action).order_by(PlatformAuditLog.seq))).scalars())


# ---------------------------------------------------------------------------
# Invite -> persisted -> emailed -> accepted
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invitation_is_persisted_with_hashed_token_and_emailed(client, db_session, org_a, outbox):
    owner = _Member(org_a.user, org_a.token)
    body = await _invite(client, owner, "New.Person@Example.com", role="editor")

    assert body["status"] == "pending"
    assert body["role"] == "editor"
    assert body["email"] == "new.person@example.com"
    assert body["email_sent"] is True
    assert "token" not in body and "token_hash" not in body

    raw = outbox.token_for("new.person@example.com")
    row = await _invitation(db_session, body["id"])
    assert row.org_id == org_a.org_id
    assert row.invited_by == org_a.user_id
    assert row.token_hash == hash_invitation_token(raw)
    assert raw not in row.token_hash
    expires = row.expires_at if row.expires_at.tzinfo else row.expires_at.replace(tzinfo=UTC)
    assert timedelta(days=6) < expires - datetime.now(UTC) <= timedelta(days=7)
    assert "invitation.created" in await _audit_actions(db_session)

    listed = await client.get(f"{TEAM}/invitations", headers=owner.headers)
    assert listed.status_code == 200
    assert [i["id"] for i in listed.json()["invitations"]] == [body["id"]]


@pytest.mark.asyncio
async def test_invitation_email_escapes_the_org_name(client, db_session, org_a, outbox):
    org_a.org.name = '<img src=x onerror="alert(1)">'
    await db_session.commit()
    await _invite(client, _Member(org_a.user, org_a.token), "x@example.com")
    html_body = outbox.sent[-1]["html"]
    assert "<img" not in html_body
    assert "&lt;img" in html_body


@pytest.mark.asyncio
async def test_new_user_accepts_and_joins_with_the_invited_role(client, db_session, org_a, outbox):
    owner = _Member(org_a.user, org_a.token)
    inv = await _invite(client, owner, "fresh@example.com", role="writer")
    token = outbox.token_for("fresh@example.com")

    preview = await client.post(f"{TEAM}/invitations/preview", json={"token": token})
    assert preview.status_code == 200
    assert preview.json()["org_name"] == org_a.org.name
    assert preview.json()["account_exists"] is False

    resp = await client.post(
        f"{TEAM}/invitations/accept-new", json={"token": token, "name": "Fresh Person", "password": PASSWORD}
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["user"]["org_id"] == str(org_a.org_id)
    assert data["user"]["role"] == "writer"

    new_headers = {"Authorization": f"Bearer {data['tokens']['access_token']}"}
    members = await client.get(f"{TEAM}/members", headers=new_headers)
    assert members.status_code == 200
    assert members.json()["current_role"] == "writer"
    assert "fresh@example.com" in {m["email"] for m in members.json()["members"]}

    row = await _invitation(db_session, inv["id"])
    assert row.status == "accepted"
    assert row.accepted_at is not None
    assert "invitation.accepted" in await _audit_actions(db_session)

    # A used token is dead.
    again = await client.post(
        f"{TEAM}/invitations/accept-new", json={"token": token, "name": "Again", "password": PASSWORD}
    )
    assert again.status_code == 404


@pytest.mark.asyncio
async def test_existing_user_accepts_and_moves_into_the_org(client, db_session, org_a, org_b, outbox):
    # A member of org B (not its last owner) is invited into org A as an editor.
    invitee = await _member(db_session, org_b.org_id, UserRole.WRITER, email="mover@example.com")
    owner = _Member(org_a.user, org_a.token)
    await _invite(client, owner, "mover@example.com", role="editor")
    token = outbox.token_for("mover@example.com")

    preview = await client.post(f"{TEAM}/invitations/preview", json={"token": token})
    assert preview.json()["account_exists"] is True
    # The account exists, so the register path refuses.
    refused = await client.post(
        f"{TEAM}/invitations/accept-new", json={"token": token, "name": "Mover", "password": PASSWORD}
    )
    assert refused.status_code == 409

    resp = await client.post(f"{TEAM}/invitations/accept", json={"token": token}, headers=invitee.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json() == {"org_id": str(org_a.org_id), "role": "editor", "reauth_required": True}

    moved = await _user(db_session, invitee.user.id)
    assert moved.org_id == org_a.org_id
    assert moved.role == UserRole.EDITOR
    # Every token named org B; the sessions are revoked, so they sign in again.
    assert (await client.get(f"{API}/users/me", headers=invitee.headers)).status_code == 401

    login = await client.post(f"{API}/auth/login", json={"email": "mover@example.com", "password": PASSWORD})
    assert login.status_code == 200
    fresh = {"Authorization": f"Bearer {login.json()['tokens']['access_token']}"}
    assert (await client.get(f"{TEAM}/members", headers=fresh)).json()["current_role"] == "editor"


@pytest.mark.asyncio
async def test_last_owner_of_a_populated_org_cannot_leave_it_by_accepting(client, db_session, org_a, org_b, outbox):
    await _member(db_session, org_b.org_id, UserRole.WRITER)  # org B has someone else in it
    org_b.user.email = "b-owner@example.com"  # the fixture's .test address is not a deliverable one
    await db_session.commit()
    await _invite(client, _Member(org_a.user, org_a.token), org_b.user.email, role="admin")
    token = outbox.token_for(org_b.user.email)

    resp = await client.post(f"{TEAM}/invitations/accept", json={"token": token}, headers=org_b.headers)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "LAST_OWNER"
    assert (await _user(db_session, org_b.user_id)).org_id == org_b.org_id


@pytest.mark.asyncio
async def test_signed_in_user_cannot_accept_an_invitation_for_another_address(client, db_session, org_a, org_b, outbox):
    await _invite(client, _Member(org_a.user, org_a.token), "someone-else@example.com")
    token = outbox.token_for("someone-else@example.com")

    resp = await client.post(f"{TEAM}/invitations/accept", json={"token": token}, headers=org_b.headers)
    assert resp.status_code == 403
    assert resp.json()["error"]["code"] == "INVITATION_EMAIL_MISMATCH"
    assert (await _user(db_session, org_b.user_id)).org_id == org_b.org_id


# ---------------------------------------------------------------------------
# Expired / revoked / resent tokens
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_expired_token_is_rejected(client, db_session, org_a, outbox):
    inv = await _invite(client, _Member(org_a.user, org_a.token), "late@example.com")
    token = outbox.token_for("late@example.com")
    row = await _invitation(db_session, inv["id"])
    row.expires_at = datetime.now(UTC) - timedelta(minutes=1)
    await db_session.commit()

    assert (await client.post(f"{TEAM}/invitations/preview", json={"token": token})).status_code == 410
    resp = await client.post(
        f"{TEAM}/invitations/accept-new", json={"token": token, "name": "Late", "password": PASSWORD}
    )
    assert resp.status_code == 410
    assert resp.json()["error"]["code"] == "INVITATION_EXPIRED"
    assert (await db_session.execute(select(User).where(User.email == "late@example.com"))).first() is None


@pytest.mark.asyncio
async def test_revoked_token_is_rejected(client, db_session, org_a, outbox):
    owner = _Member(org_a.user, org_a.token)
    inv = await _invite(client, owner, "gone@example.com")
    token = outbox.token_for("gone@example.com")

    revoked = await client.delete(f"{TEAM}/invitations/{inv['id']}", headers=owner.headers)
    assert revoked.status_code == 200
    assert revoked.json()["status"] == "revoked"
    assert "invitation.revoked" in await _audit_actions(db_session)

    resp = await client.post(
        f"{TEAM}/invitations/accept-new", json={"token": token, "name": "Gone", "password": PASSWORD}
    )
    assert resp.status_code == 404
    listed = await client.get(f"{TEAM}/invitations", headers=owner.headers)
    assert listed.json()["total"] == 0


@pytest.mark.asyncio
async def test_resend_issues_a_new_link_and_kills_the_old_one(client, db_session, org_a, outbox):
    owner = _Member(org_a.user, org_a.token)
    inv = await _invite(client, owner, "twice@example.com")
    old = outbox.token_for("twice@example.com")

    resp = await client.post(f"{TEAM}/invitations/{inv['id']}/resend", headers=owner.headers)
    assert resp.status_code == 200
    assert resp.json()["send_count"] == 2
    new = outbox.token_for("twice@example.com")
    assert new != old
    assert (await client.post(f"{TEAM}/invitations/preview", json={"token": old})).status_code == 404
    assert (await client.post(f"{TEAM}/invitations/preview", json={"token": new})).status_code == 200
    assert "invitation.resent" in await _audit_actions(db_session)


@pytest.mark.asyncio
async def test_duplicate_pending_invitation_and_existing_member_are_refused(client, db_session, team, outbox):
    owner = team["owner"]
    await _invite(client, owner, "dup@example.com")
    dup = await client.post(f"{TEAM}/invitations", json={"email": "dup@example.com"}, headers=owner.headers)
    assert dup.status_code == 409
    assert dup.json()["error"]["code"] == "INVITE_EXISTS"

    member = await client.post(f"{TEAM}/invitations", json={"email": team["writer"].user.email}, headers=owner.headers)
    assert member.status_code == 409
    assert member.json()["error"]["code"] == "ALREADY_MEMBER"


@pytest.mark.asyncio
async def test_old_role_vocabulary_is_rejected(client, team):
    resp = await client.post(
        f"{TEAM}/invitations", json={"email": "m@example.com", "role": "member"}, headers=team["owner"].headers
    )
    assert resp.status_code == 422
    resp = await client.post(
        f"{API}/orgs/{team['owner'].user.org_id}/invitations",
        json={"email": "m@example.com", "role": "member"},
        headers=team["owner"].headers,
    )
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_org_router_invitations_are_real(client, db_session, team, outbox):
    """The /orgs/{org_id}/invitations family uses the same persisted invitations."""
    owner = team["owner"]
    org_id = owner.user.org_id
    resp = await client.post(
        f"{API}/orgs/{org_id}/invitations",
        json={"email": "via-org@example.com", "role": "viewer"},
        headers=owner.headers,
    )
    assert resp.status_code == 201
    inv_id = resp.json()["id"]
    listed = await client.get(f"{API}/orgs/{org_id}/invitations", headers=owner.headers)
    assert [i["id"] for i in listed.json()["invitations"]] == [inv_id]
    assert (
        await client.post(f"{API}/orgs/{org_id}/invitations/{inv_id}/resend", headers=owner.headers)
    ).status_code == 200
    assert (await client.delete(f"{API}/orgs/{org_id}/invitations/{inv_id}", headers=owner.headers)).status_code == 200
    # Members other than owner/admin may not see pending invitations (emails).
    assert (await client.get(f"{API}/orgs/{org_id}/invitations", headers=team["editor"].headers)).status_code == 403


# ---------------------------------------------------------------------------
# Member removal revokes access
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_removed_member_loses_access_on_the_next_request(client, db_session, team):
    owner, writer = team["owner"], team["writer"]
    assert (await client.get(f"{API}/users/me", headers=writer.headers)).status_code == 200
    key = ApiKey(
        org_id=owner.user.org_id, created_by=writer.user.id, key_hash=uuid.uuid4().hex, prefix="spf_test", name="k"
    )
    db_session.add(key)
    await db_session.commit()

    resp = await client.delete(f"{TEAM}/members/{writer.user.id}", headers=owner.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["sessions_revoked"] == 1
    assert resp.json()["api_keys_revoked"] == 1

    assert (await client.get(f"{API}/users/me", headers=writer.headers)).status_code == 401
    assert (await client.get(f"{TEAM}/members", headers=writer.headers)).status_code == 401

    writer_id, key_id = writer.user.id, key.id
    session_row = (
        await db_session.execute(
            select(UserSession).where(UserSession.user_id == writer_id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert session_row.revoked_at is not None
    with tenant_bypass("test: read the removed member's key (api_keys is a tenant table, Q-01)"):
        key_active = (await db_session.execute(select(ApiKey.is_active).where(ApiKey.id == key_id))).scalar_one()
    assert key_active is False

    # They keep an account, in a workspace of their own, and are gone from the list.
    removed = await _user(db_session, writer.user.id)
    assert removed.org_id != owner.user.org_id
    assert removed.deleted_at is None
    listed = await client.get(f"{TEAM}/members", headers=owner.headers)
    assert writer.user.id not in {uuid.UUID(m["user_id"]) for m in listed.json()["members"]}
    assert "member.removed" in await _audit_actions(db_session)


@pytest.mark.asyncio
async def test_admin_cannot_remove_or_demote_an_owner_and_cannot_grant_owner(client, team, outbox):
    admin, owner = team["admin"], team["owner"]
    assert (await client.delete(f"{TEAM}/members/{owner.user.id}", headers=admin.headers)).status_code == 403
    resp = await client.patch(f"{TEAM}/members/{owner.user.id}", json={"role": "viewer"}, headers=admin.headers)
    assert resp.status_code == 403
    resp = await client.patch(f"{TEAM}/members/{team['writer'].user.id}", json={"role": "owner"}, headers=admin.headers)
    assert resp.status_code == 403
    resp = await client.post(
        f"{TEAM}/invitations", json={"email": "o@example.com", "role": "owner"}, headers=admin.headers
    )
    assert resp.status_code == 403
    # ...but an admin does manage the other roles.
    resp = await client.patch(
        f"{TEAM}/members/{team['writer'].user.id}", json={"role": "editor"}, headers=admin.headers
    )
    assert resp.status_code == 200
    assert (await client.delete(f"{TEAM}/members/{team['viewer'].user.id}", headers=admin.headers)).status_code == 200


@pytest.mark.asyncio
async def test_last_owner_cannot_be_demoted_or_removed(client, db_session, team):
    owner = team["owner"]
    resp = await client.patch(f"{TEAM}/members/{owner.user.id}", json={"role": "admin"}, headers=owner.headers)
    assert resp.status_code == 409
    assert resp.json()["error"]["code"] == "LAST_OWNER"
    assert (await client.delete(f"{TEAM}/members/{owner.user.id}", headers=owner.headers)).status_code == 400

    # With a second owner, the first may step down, and then the second is the last.
    second = await client.patch(
        f"{TEAM}/members/{team['admin'].user.id}", json={"role": "owner"}, headers=owner.headers
    )
    assert second.status_code == 200
    assert (
        await client.patch(f"{TEAM}/members/{owner.user.id}", json={"role": "admin"}, headers=owner.headers)
    ).status_code == 200
    resp = await client.patch(
        f"{TEAM}/members/{team['admin'].user.id}", json={"role": "editor"}, headers=team["admin"].headers
    )
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_role_change_takes_effect_and_is_audited(client, db_session, team):
    owner, viewer = team["owner"], team["viewer"]
    assert (await client.get(f"{TEAM}/invitations", headers=viewer.headers)).status_code == 403
    resp = await client.patch(f"{TEAM}/members/{viewer.user.id}", json={"role": "admin"}, headers=owner.headers)
    assert resp.status_code == 200
    assert resp.json()["role"] == "admin"
    # Roles are read from the database per request: the same token now manages.
    assert (await client.get(f"{TEAM}/invitations", headers=viewer.headers)).status_code == 200
    row = (
        await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "member.role_changed"))
    ).scalar_one()
    assert row.metadata_ == {"old_role": "viewer", "new_role": "admin"}

    # The settings org sub-module follows the same vocabulary: viewers may not
    # read it (FX-01's decision), admins may update it.
    url = f"{API}/settings/organization"
    assert (await client.get(url, headers=team["writer"].headers)).status_code == 200
    assert (await client.patch(url, json={"imprint_name": "X"}, headers=team["writer"].headers)).status_code == 403
    resp = await client.patch(url, json={"imprint_name": "Promoted"}, headers=viewer.headers)
    assert resp.status_code == 200
    assert {m["role"] for m in resp.json()["team_members"]} == {"owner", "admin", "editor", "writer"}


# ---------------------------------------------------------------------------
# Only owner/admin manage
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize("role", ["editor", "writer", "viewer"])
async def test_non_managers_cannot_manage_members(client, db_session, team, outbox, role):
    actor = team[role]
    owner = team["owner"]
    inv = await _invite(client, owner, f"target-{role}@example.com")
    target = team["viewer"] if role != "viewer" else team["writer"]

    members = await client.get(f"{TEAM}/members", headers=actor.headers)
    assert members.status_code == 200
    assert members.json()["can_manage"] is False

    for method, url, body in (
        ("POST", f"{TEAM}/invitations", {"email": "nope@example.com"}),
        ("GET", f"{TEAM}/invitations", None),
        ("POST", f"{TEAM}/invitations/{inv['id']}/resend", None),
        ("DELETE", f"{TEAM}/invitations/{inv['id']}", None),
        ("PATCH", f"{TEAM}/members/{target.user.id}", {"role": "viewer"}),
        ("DELETE", f"{TEAM}/members/{target.user.id}", None),
    ):
        resp = await client.request(method, url, json=body, headers=actor.headers)
        assert resp.status_code == 403, (method, url, resp.status_code)

    assert (await _user(db_session, target.user.id)).org_id == owner.user.org_id
    assert (await _invitation(db_session, inv["id"])).status == "pending"


# ---------------------------------------------------------------------------
# Two orgs
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_org_b_cannot_see_or_touch_org_a_invitations_or_members(client, db_session, team, org_b, outbox):
    owner_a = team["owner"]
    inv = await _invite(client, owner_a, "a-only@example.com")
    b = org_b.headers

    listed = await client.get(f"{TEAM}/invitations", headers=b)
    assert listed.status_code == 200 and listed.json()["total"] == 0
    members = await client.get(f"{TEAM}/members", headers=b)
    assert {m["user_id"] for m in members.json()["members"]} == {str(org_b.user_id)}

    assert (await client.post(f"{TEAM}/invitations/{inv['id']}/resend", headers=b)).status_code == 404
    assert (await client.delete(f"{TEAM}/invitations/{inv['id']}", headers=b)).status_code == 404
    victim = team["writer"].user.id
    assert (await client.patch(f"{TEAM}/members/{victim}", json={"role": "viewer"}, headers=b)).status_code == 404
    assert (await client.delete(f"{TEAM}/members/{victim}", headers=b)).status_code == 404

    org_a_id = owner_a.user.org_id
    assert (await client.get(f"{API}/orgs/{org_a_id}/invitations", headers=b)).status_code == 403
    assert (
        await client.post(f"{API}/orgs/{org_a_id}/invitations", json={"email": "x@example.com"}, headers=b)
    ).status_code == 403
    assert (await client.delete(f"{API}/orgs/{org_a_id}/invitations/{inv['id']}", headers=b)).status_code == 403

    # Nothing in org A changed.
    assert (await _invitation(db_session, inv["id"])).status == "pending"
    assert (await _user(db_session, victim)).org_id == org_a_id
    assert (await _user(db_session, victim)).role == UserRole.WRITER
