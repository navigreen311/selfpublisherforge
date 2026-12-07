"""P-12: personal data export and erasure, end to end through the API and the tasks.

Fails on main: the privacy router there has no routes (every call is 404/405)
and ``app.modules.privacy.service`` / ``app.tasks.privacy`` do not exist.

The negative assertions are the point: another user (same org or another org)
cannot see, download or cancel someone's request, an export never contains
another user's rows, and an erasure never touches anyone but the requester.
"""

from __future__ import annotations

import io
import json
import uuid
import zipfile
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.audit import record_audit, verify_chain
from app.core.security import create_access_token, hash_password
from app.core.tenant import tenant_bypass
from app.models.content import Chapter, ChapterVersion, ContentType, Manuscript
from app.models.platform import PlatformAuditLog
from app.models.project import Book, Project
from app.models.user import ApiKey, OAuthAccount, User, UserSession
from app.modules.notifications.models import Notification, NotificationType
from app.modules.privacy import router as privacy_router
from app.modules.privacy import service, storage
from app.modules.privacy.models import PrivacyRequest
from app.tasks.privacy import erase_async, export_async

PASSWORD = "Correct-Horse-Battery-1"


# ---------------------------------------------------------------------------
# Fixtures and helpers
# ---------------------------------------------------------------------------


class MemoryStore:
    def __init__(self):
        self.objects: dict[str, bytes] = {}

    def put(self, key, data):
        self.objects[key] = data

    def get(self, key):
        return self.objects[key]

    def delete(self, key):
        self.objects.pop(key, None)


@pytest.fixture
def store(monkeypatch):
    s = MemoryStore()
    monkeypatch.setattr(storage, "get_export_store", lambda: s)
    return s


@pytest.fixture
def queued(monkeypatch):
    """Record what the routes hand to Celery instead of needing a broker."""
    calls: dict[str, list] = {"export": [], "erase": []}
    monkeypatch.setattr(privacy_router, "enqueue_export", lambda rid: calls["export"].append(rid))
    monkeypatch.setattr(privacy_router, "enqueue_erasure", lambda rid, eta: calls["erase"].append((rid, eta)))
    return calls


class _Reuse:
    """A session factory that hands the tasks the test's own session."""

    def __init__(self, session):
        self.session = session

    def __call__(self):
        return self

    async def __aenter__(self):
        return self.session

    async def __aexit__(self, *exc):
        return False


class Member:
    def __init__(self, user, token):
        self.user = user
        self.token = token
        self.id = user.id  # captured: the ORM attribute expires with the session

    @property
    def headers(self):
        return {"Authorization": f"Bearer {self.token}"}


async def _member(db, org_id, *, role="writer", email=None, password=PASSWORD) -> Member:
    user = User(
        id=uuid.uuid4(),
        org_id=org_id,
        email=email or f"{uuid.uuid4().hex[:10]}@example.com",
        password_hash=hash_password(password),
        name="Ada Lovelace",
        role=role,
        is_active=True,
        avatar_url="https://cdn.example.com/ada.png",
        preferences={"theme": "dark"},
    )
    db.add(user)
    await db.flush()
    sess = UserSession(
        id=uuid.uuid4(),
        user_id=user.id,
        ip_address="203.0.113.7",
        user_agent="Mozilla/5.0 Ada",
        expires_at=datetime.now(UTC) + timedelta(days=7),
    )
    db.add(sess)
    await db.flush()
    token = create_access_token({"sub": str(user.id), "org_id": str(org_id), "role": role, "sid": str(sess.id)})
    await db.commit()
    return Member(user, token)


async def _seed_personal_data(db, org_id, user_id, marker: str):
    """A notification, an API key, an OAuth link, an authored chapter version."""
    db.add(
        Notification(
            id=uuid.uuid4(),
            org_id=org_id,
            user_id=user_id,
            type=NotificationType.INFO,
            title=f"note-{marker}",
            message="m",
        )
    )
    db.add(
        ApiKey(
            id=uuid.uuid4(),
            org_id=org_id,
            created_by=user_id,
            key_hash=f"hash-{marker}",
            prefix="spf_",
            name=f"key-{marker}",
        )
    )
    db.add(
        OAuthAccount(
            id=uuid.uuid4(),
            user_id=user_id,
            provider="github",
            provider_user_id=f"gh-{marker}",
            provider_email=f"{marker}@github.example.com",
            access_token=f"oauth-secret-{marker}",
        )
    )
    project = Project(id=uuid.uuid4(), org_id=org_id, title=f"proj-{marker}", type="book", status="draft")
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title=f"book-{marker}")
    db.add(book)
    await db.flush()
    ms = Manuscript(id=uuid.uuid4(), book_id=book.id, content_type=ContentType.FICTION)
    db.add(ms)
    await db.flush()
    ch = Chapter(id=uuid.uuid4(), manuscript_id=ms.id, title=f"ch-{marker}", order_index=0)
    db.add(ch)
    await db.flush()
    cv = ChapterVersion(id=uuid.uuid4(), chapter_id=ch.id, content={"text": f"words-{marker}"}, created_by=user_id)
    db.add(cv)
    await db.commit()
    return cv.id


def _zip(data: bytes) -> dict[str, object]:
    with zipfile.ZipFile(io.BytesIO(data)) as zf:
        return {name: json.loads(zf.read(name)) for name in zf.namelist()}


async def _request(db, request_id) -> PrivacyRequest:
    from app.core.tenant import tenant_bypass

    with tenant_bypass("pytest: read a privacy request"):
        db.expire_all()
        return (await db.execute(select(PrivacyRequest).where(PrivacyRequest.id == request_id))).scalar_one()


async def _audit_snapshot(db):
    rows = (await db.execute(select(PlatformAuditLog).order_by(PlatformAuditLog.seq))).scalars().all()
    return [
        (r.seq, r.hash, r.prev_hash, r.action, r.actor_user_id, r.org_id, json.dumps(r.metadata_, sort_keys=True))
        for r in rows
    ]


async def _make_due(db, request_id):
    req = await _request(db, request_id)
    req.scheduled_for = datetime.now(UTC) - timedelta(minutes=1)
    await db.commit()


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_export_contains_my_data_and_nobody_elses(db_session, client, org_a, org_b, store, queued):
    org_id_str = str(org_a.org_id)  # read before commits expire the row
    me = await _member(db_session, org_a.org_id, email="me@example.com")
    colleague = await _member(db_session, org_a.org_id, email="colleague@example.com")
    stranger = await _member(db_session, org_b.org_id, email="stranger@example.com")
    await _seed_personal_data(db_session, org_a.org_id, me.id, "MINE")
    await _seed_personal_data(db_session, org_a.org_id, colleague.id, "COLLEAGUE")
    await _seed_personal_data(db_session, org_b.org_id, stranger.id, "STRANGER")

    resp = await client.post("/api/v1/privacy/exports", headers=me.headers)
    assert resp.status_code == 202, resp.text
    rid = uuid.UUID(resp.json()["id"])
    assert resp.json()["status"] == "pending"
    assert queued["export"] == [rid]

    # A second request while one is pending is refused.
    again = await client.post("/api/v1/privacy/exports", headers=me.headers)
    assert again.status_code == 409

    result = await export_async(str(rid), org_id_str, session_factory=_Reuse(db_session))
    assert result["status"] == "ready"

    dl = await client.get(f"/api/v1/privacy/exports/{rid}/download", headers=me.headers)
    assert dl.status_code == 200, dl.text
    assert dl.headers["content-type"] == "application/zip"
    assert "attachment" in dl.headers["content-disposition"]
    assert dl.headers["cache-control"] == "no-store"

    files = _zip(dl.content)
    assert files["manifest.json"]["user_id"] == str(me.id)
    assert files["data/profile.json"][0]["email"] == "me@example.com"
    assert [n["title"] for n in files["data/notifications.json"]] == ["note-MINE"]
    assert [k["name"] for k in files["data/api_keys.json"]] == ["key-MINE"]
    assert files["data/chapter_versions.json"][0]["content"] == {"text": "words-MINE"}
    assert files["data/sessions.json"][0]["ip_address"] == "203.0.113.7"
    actions = [a["action"] for a in files["data/audit_log.json"]]
    assert "privacy.export_requested" in actions

    blob = dl.content.decode("latin-1") + json.dumps(files)
    for foreign in ("COLLEAGUE", "STRANGER", "colleague@example.com", "stranger@example.com"):
        assert foreign not in blob
    # Secrets never leave.
    for secret in ("hash-MINE", "oauth-secret-MINE", "password_hash", "$2b$"):
        assert secret not in blob


@pytest.mark.asyncio
async def test_nobody_else_can_download_or_see_my_export(db_session, client, org_a, org_b, store, queued):
    org_id_str = str(org_a.org_id)  # read before commits expire the row
    me = await _member(db_session, org_a.org_id)
    colleague = await _member(db_session, org_a.org_id, role="owner")
    stranger = await _member(db_session, org_b.org_id, role="owner")
    rid = uuid.UUID((await client.post("/api/v1/privacy/exports", headers=me.headers)).json()["id"])
    await export_async(str(rid), org_id_str, session_factory=_Reuse(db_session))

    for other in (colleague, stranger):
        resp = await client.get(f"/api/v1/privacy/exports/{rid}/download", headers=other.headers)
        assert resp.status_code == 404
        listed = (await client.get("/api/v1/privacy/requests", headers=other.headers)).json()["items"]
        assert str(rid) not in [r["id"] for r in listed]
    # The org's owner token (fixture) cannot reach it either.
    assert (await client.get(f"/api/v1/privacy/exports/{rid}/download", headers=org_a.headers)).status_code == 404

    mine = (await client.get("/api/v1/privacy/requests", headers=me.headers)).json()
    assert [r["id"] for r in mine["items"]] == [str(rid)]
    assert mine["export_ttl_hours"] == 48
    assert mine["erasure_grace_days"] == 7


@pytest.mark.asyncio
async def test_export_expires_after_the_ttl(db_session, client, org_a, store, queued):
    org_id_str = str(org_a.org_id)  # read before commits expire the row
    me = await _member(db_session, org_a.org_id)
    rid = uuid.UUID((await client.post("/api/v1/privacy/exports", headers=me.headers)).json()["id"])
    await export_async(str(rid), org_id_str, session_factory=_Reuse(db_session))
    req = await _request(db_session, rid)
    ttl = req.expires_at.replace(tzinfo=UTC) - req.completed_at.replace(tzinfo=UTC)
    assert ttl == timedelta(hours=48)
    assert len(store.objects) == 1

    req.expires_at = datetime.now(UTC) - timedelta(seconds=1)
    await db_session.commit()

    resp = await client.get(f"/api/v1/privacy/exports/{rid}/download", headers=me.headers)
    assert resp.status_code == 410
    assert (await _request(db_session, rid)).status == "expired"
    assert store.objects == {}  # the bundle is deleted, not just hidden


@pytest.mark.asyncio
async def test_download_before_ready_is_refused(db_session, client, org_a, store, queued):
    me = await _member(db_session, org_a.org_id)
    rid = (await client.post("/api/v1/privacy/exports", headers=me.headers)).json()["id"]
    resp = await client.get(f"/api/v1/privacy/exports/{rid}/download", headers=me.headers)
    assert resp.status_code == 409


@pytest.mark.asyncio
async def test_export_queue_outage_is_reported_not_faked(db_session, client, org_a, store, monkeypatch):
    def broken(_rid):
        raise ConnectionError("broker down")

    monkeypatch.setattr(privacy_router, "enqueue_export", broken)
    me = await _member(db_session, org_a.org_id)
    resp = await client.post("/api/v1/privacy/exports", headers=me.headers)
    assert resp.status_code == 503
    items = (await client.get("/api/v1/privacy/requests", headers=me.headers)).json()["items"]
    assert items[0]["status"] == "failed"


@pytest.mark.asyncio
async def test_storage_failure_marks_the_export_failed(db_session, client, org_a, queued, monkeypatch):
    org_id_str = str(org_a.org_id)  # read before commits expire the row

    class Broken(MemoryStore):
        def put(self, key, data):
            raise OSError("s3 down")

    monkeypatch.setattr(storage, "get_export_store", lambda: Broken())
    me = await _member(db_session, org_a.org_id)
    rid = uuid.UUID((await client.post("/api/v1/privacy/exports", headers=me.headers)).json()["id"])
    assert (await export_async(str(rid), org_id_str, session_factory=_Reuse(db_session)))["status"] == "failed"
    req = await _request(db_session, rid)
    assert req.status == "failed"
    assert "s3" not in (req.error or "")  # a user-safe message, not the exception text
    # Re-running a finished request is a no-op.
    assert (await export_async(str(rid), org_id_str, session_factory=_Reuse(db_session)))["status"] == "failed"


# ---------------------------------------------------------------------------
# Erasure: request, re-auth, grace period, cancel
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_erasure_requires_the_password(db_session, client, org_a, queued):
    me = await _member(db_session, org_a.org_id)
    resp = await client.post("/api/v1/privacy/erasure", json={"password": "wrong", "confirm": True}, headers=me.headers)
    assert resp.status_code == 403
    assert queued["erase"] == []
    items = (await client.get("/api/v1/privacy/requests", headers=me.headers)).json()["items"]
    assert items == []
    failed = (
        (
            await db_session.execute(
                select(PlatformAuditLog).where(PlatformAuditLog.action == "privacy.erasure_reauth_failed")
            )
        )
        .scalars()
        .all()
    )
    assert [r.actor_user_id for r in failed] == [me.id]

    unconfirmed = await client.post(
        "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": False}, headers=me.headers
    )
    assert unconfirmed.status_code == 422


@pytest.mark.asyncio
async def test_grace_period_and_cancel(db_session, client, org_a, org_b, queued):
    org_id_str = str(org_a.org_id)  # read before commits expire the row
    me = await _member(db_session, org_a.org_id, email="ada@example.com")
    stranger = await _member(db_session, org_b.org_id)
    colleague = await _member(db_session, org_a.org_id, role="owner")

    resp = await client.post(
        "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=me.headers
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    rid = uuid.UUID(body["id"])
    assert body["status"] == "scheduled"
    when = datetime.fromisoformat(body["scheduled_for"]).replace(tzinfo=UTC)
    assert timedelta(days=6, hours=23) < when - datetime.now(UTC) <= timedelta(days=7)
    assert queued["erase"][0][0] == rid

    dup = await client.post("/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=me.headers)
    assert dup.status_code == 409

    # Delivered before the grace period ends: nothing happens.
    assert (await erase_async(str(rid), org_id_str, session_factory=_Reuse(db_session)))["results"][
        str(rid)
    ] == "not_due"
    await db_session.refresh(me.user)
    assert me.user.email == "ada@example.com"

    # Nobody else can cancel it.
    for other in (stranger, colleague):
        assert (await client.post(f"/api/v1/privacy/erasure/{rid}/cancel", headers=other.headers)).status_code == 404

    cancel = await client.post(f"/api/v1/privacy/erasure/{rid}/cancel", headers=me.headers)
    assert cancel.status_code == 200
    assert cancel.json()["status"] == "cancelled"
    assert (await client.post(f"/api/v1/privacy/erasure/{rid}/cancel", headers=me.headers)).status_code == 409

    # Even once due, a cancelled request is never executed.
    await _make_due(db_session, rid)
    assert (await erase_async(str(rid), org_id_str, session_factory=_Reuse(db_session)))["results"][
        str(rid)
    ] == "cancelled"
    await db_session.refresh(me.user)
    assert me.user.email == "ada@example.com"
    assert me.user.is_active

    actions = [
        a
        for (a,) in (
            await db_session.execute(select(PlatformAuditLog.action).where(PlatformAuditLog.actor_user_id == me.id))
        ).all()
    ]
    assert "privacy.erasure_requested" in actions
    assert "privacy.erasure_cancelled" in actions


# ---------------------------------------------------------------------------
# Erasure: execution
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_erasure_pseudonymises_me_preserves_audit_and_spares_everyone_else(
    db_session, client, org_a, org_b, store, queued
):
    org_id_str = str(org_a.org_id)  # read before commits expire the row
    me = await _member(db_session, org_a.org_id, email="ada@example.com")
    colleague = await _member(db_session, org_a.org_id, email="grace@example.com")
    stranger = await _member(db_session, org_b.org_id, email="linus@example.com")
    my_cv = await _seed_personal_data(db_session, org_a.org_id, me.id, "MINE")
    col_cv = await _seed_personal_data(db_session, org_a.org_id, colleague.id, "COLLEAGUE")
    await _seed_personal_data(db_session, org_b.org_id, stranger.id, "STRANGER")
    # Some audit history before the erasure, including rows naming me.
    await record_audit(db_session, actor_user_id=me.id, org_id=org_a.org_id, action="auth.login", ip="203.0.113.7")
    await record_audit(db_session, actor_user_id=colleague.id, org_id=org_a.org_id, action="auth.login")
    await db_session.commit()

    # Positive control: I can log in before the erasure.
    ok = await client.post("/api/v1/auth/login", json={"email": "ada@example.com", "password": PASSWORD})
    assert ok.status_code == 200, ok.text

    # A ready export of mine, which erasure must delete from storage.
    exp = uuid.UUID((await client.post("/api/v1/privacy/exports", headers=me.headers)).json()["id"])
    await export_async(str(exp), org_id_str, session_factory=_Reuse(db_session))
    assert store.objects

    rid = uuid.UUID(
        (
            await client.post(
                "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=me.headers
            )
        ).json()["id"]
    )
    await _make_due(db_session, rid)
    before = await _audit_snapshot(db_session)

    # The no-argument sweep finds and runs it.
    result = await erase_async(None, session_factory=_Reuse(db_session))
    assert result["results"] == {str(rid): "completed"}
    db_session.expire_all()

    # --- I am gone -------------------------------------------------------
    erased = (await db_session.execute(select(User).where(User.id == me.id))).scalar_one()
    assert erased.email == service.tombstone_email(me.id)
    assert erased.email.endswith("@erased.invalid")
    assert erased.name == "Erased user"
    assert erased.avatar_url is None and erased.preferences is None
    assert erased.is_active is False and erased.deleted_at is not None
    assert erased.mfa_secret is None

    assert (
        await client.post("/api/v1/auth/login", json={"email": "ada@example.com", "password": PASSWORD})
    ).status_code == 401
    assert (await client.get("/api/v1/privacy/requests", headers=me.headers)).status_code == 401

    sessions = (await db_session.execute(select(UserSession).where(UserSession.user_id == me.id))).scalars().all()
    assert sessions and all(
        s.revoked_at is not None and s.ip_address is None and s.user_agent is None for s in sessions
    )
    with tenant_bypass("test: read rows after erasure (api_keys, notifications are tenant tables, Q-01)"):
        keys = (await db_session.execute(select(ApiKey).where(ApiKey.created_by == me.id))).scalars().all()
        assert keys and not any(k.is_active for k in keys)
        assert (await db_session.execute(select(OAuthAccount).where(OAuthAccount.user_id == me.id))).first() is None
        assert (await db_session.execute(select(Notification).where(Notification.user_id == me.id))).first() is None

    # Org-owned content stays, without my name on it.
    cv = (await db_session.execute(select(ChapterVersion).where(ChapterVersion.id == my_cv))).scalar_one()
    assert cv.created_by is None
    assert cv.content == {"text": "words-MINE"}

    assert store.objects == {}
    assert (await _request(db_session, exp)).status == "expired"
    assert (await _request(db_session, rid)).status == "completed"

    # --- the audit log is untouched and still verifies --------------------
    after = await _audit_snapshot(db_session)
    assert after[: len(before)] == before
    appended = after[len(before) :]
    # The erasure itself, then P-01's record of the refused post-erasure login.
    assert [row[3] for row in appended] == ["privacy.erasure_completed", "auth.login_failed"]
    assert appended[0][4] == me.id  # the tombstone id, not removed
    # The refused login no longer resolves to the user and stores no plain email.
    assert appended[1][4] is None
    assert "ada@example.com" not in appended[1][6]
    chain = await verify_chain(db_session)
    assert chain.ok, chain

    # --- nobody else was touched -------------------------------------------
    for person, email in ((colleague, "grace@example.com"), (stranger, "linus@example.com")):
        row = (await db_session.execute(select(User).where(User.id == person.id))).scalar_one()
        assert row.email == email and row.is_active and row.name == "Ada Lovelace"
        assert (await client.get("/api/v1/privacy/requests", headers=person.headers)).status_code == 200
        with tenant_bypass("test: read rows after erasure (api_keys, notifications are tenant tables, Q-01)"):
            notes = (
                (await db_session.execute(select(Notification).where(Notification.user_id == person.id)))
                .scalars()
                .all()
            )
            keys = (await db_session.execute(select(ApiKey).where(ApiKey.created_by == person.id))).scalars().all()
        assert len(notes) == 1
        assert keys and all(k.is_active for k in keys)
    cv = (await db_session.execute(select(ChapterVersion).where(ChapterVersion.id == col_cv))).scalar_one()
    assert cv.created_by == colleague.id

    # Re-running is a no-op.
    assert (await erase_async(str(rid), org_id_str, session_factory=_Reuse(db_session)))["results"][
        str(rid)
    ] == "completed"


@pytest.mark.asyncio
async def test_last_owner_with_members_is_refused(db_session, client, org_a, queued):
    """org_a's fixture owner is the only owner; adding a member makes them 'last owner'."""
    owner = await _member(db_session, org_a.org_id, role="owner")
    # The org_a fixture owner exists too, so first prove a second owner unblocks...
    resp = await client.post(
        "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=owner.headers
    )
    assert resp.status_code == 201
    await client.post(f"/api/v1/privacy/erasure/{resp.json()['id']}/cancel", headers=owner.headers)

    # ...then demote the other owner: now `owner` is the last owner with members.
    org_a.user.role = "editor"
    db_session.add(org_a.user)
    await db_session.commit()
    refused = await client.post(
        "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=owner.headers
    )
    assert refused.status_code == 409
    assert "Transfer ownership" in refused.text

    # A non-owner member may always erase themselves.
    writer = await _member(db_session, org_a.org_id, role="writer")
    ok = await client.post(
        "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=writer.headers
    )
    assert ok.status_code == 201


@pytest.mark.asyncio
async def test_sole_member_owner_may_erase(db_session, client, org_b, queued):
    """An owner alone in their org leaves nobody without an owner."""
    from app.core.tenant import tenant_bypass

    solo_org = uuid.uuid4()
    from app.models.organization import Organization

    db_session.add(Organization(id=solo_org, name="Solo", slug="solo"))
    await db_session.commit()
    solo = await _member(db_session, solo_org, role="owner")
    with tenant_bypass("pytest"):
        assert await service.is_last_owner_with_members(db_session, solo.user) is False
    resp = await client.post(
        "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=solo.headers
    )
    assert resp.status_code == 201


@pytest.mark.asyncio
async def test_last_owner_is_rechecked_when_the_erasure_runs(db_session, client, org_a, queued):
    """Ownership can change during the grace period; the task re-checks it."""
    org_id_str = str(org_a.org_id)  # read before commits expire the row
    owner = await _member(db_session, org_a.org_id, role="owner")
    rid = uuid.UUID(
        (
            await client.post(
                "/api/v1/privacy/erasure", json={"password": PASSWORD, "confirm": True}, headers=owner.headers
            )
        ).json()["id"]
    )
    org_a.user.role = "viewer"  # the other owner is demoted meanwhile
    db_session.add(org_a.user)
    await db_session.commit()
    await _make_due(db_session, rid)

    assert (await erase_async(str(rid), org_id_str, session_factory=_Reuse(db_session)))["results"][
        str(rid)
    ] == "blocked"
    await db_session.refresh(owner.user)
    assert owner.user.is_active and owner.user.deleted_at is None
    req = await _request(db_session, rid)
    assert req.status == "blocked" and "Transfer ownership" in (req.error or "")


@pytest.mark.asyncio
async def test_missing_or_wrong_kind_request_ids_do_nothing(db_session, org_a):
    assert await service.execute_erasure(db_session, uuid.uuid4()) == "missing"
    assert await service.run_export(db_session, uuid.uuid4()) == "missing"


@pytest.mark.asyncio
async def test_inventory_route_describes_the_policy(client, org_a):
    resp = await client.get("/api/v1/privacy/inventory", headers=org_a.headers)
    assert resp.status_code == 200
    sections = {s["section"]: s for s in resp.json()["sections"]}
    assert sections["audit_log"]["on_erasure"] == "keep"
    assert sections["profile"]["on_erasure"] == "pseudonymise"
    assert (await client.get("/api/v1/privacy/inventory")).status_code in (401, 403)


def test_task_names_match_the_registered_contract():
    from app.tasks import celery_app
    from app.tasks.config import TASK_ROUTES

    assert "privacy.export" in celery_app.tasks
    assert "privacy.erase" in celery_app.tasks
    assert "privacy.export" in TASK_ROUTES and "privacy.erase" in TASK_ROUTES
