"""Platform audit log and event outbox (P-00).

Fails on main: app.core.audit, app.models.platform and emit_event do not
exist there (import error), and no call site records an audit row.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import delete, select, text, update

from app.core.audit import compute_hash, record_audit, verify_chain
from app.core.events import emit_event
from app.models.organization import Organization
from app.models.platform import AuditLogImmutableError, PlatformAuditLog, PlatformEvent

ORG = uuid.uuid4()
ACTOR = uuid.uuid4()


async def _three_rows(db) -> list[PlatformAuditLog]:
    rows = []
    for i in range(3):
        rows.append(
            await record_audit(
                db,
                actor_user_id=ACTOR,
                org_id=ORG,
                action="test.action",
                target_type="thing",
                target_id=uuid.uuid4(),
                metadata={"i": i, "when": uuid.uuid4()},
                ip="203.0.113.7",
            )
        )
    await db.commit()
    return rows


# ---------------------------------------------------------------------------
# record_audit + the hash chain
# ---------------------------------------------------------------------------


async def test_rows_form_a_verifiable_chain(db_session):
    rows = await _three_rows(db_session)
    assert [r.seq for r in rows] == [1, 2, 3]
    assert rows[0].prev_hash is None
    assert rows[1].prev_hash == rows[0].hash
    assert rows[2].prev_hash == rows[1].hash
    result = await verify_chain(db_session)
    assert result.ok and result.rows_checked == 3


async def test_metadata_is_normalised_to_json(db_session):
    target = uuid.uuid4()
    row = await record_audit(
        db_session, actor_user_id=None, org_id=None, action="system.check", target_id=target, metadata={"u": target}
    )
    assert row.metadata_ == {"u": str(target)}
    assert row.target_id == str(target)


async def test_tampering_with_a_row_is_detected(db_session):
    await _three_rows(db_session)
    # Bypass the ORM guard the way a direct SQL edit would.
    await db_session.execute(text("UPDATE platform_audit_log SET action = 'test.forged' WHERE seq = 2"))
    await db_session.commit()
    db_session.expire_all()
    result = await verify_chain(db_session)
    assert not result.ok
    assert result.first_bad_seq == 2


async def test_removing_a_row_is_detected(db_session):
    await _three_rows(db_session)
    await db_session.execute(text("DELETE FROM platform_audit_log WHERE seq = 2"))
    await db_session.commit()
    db_session.expire_all()
    result = await verify_chain(db_session)
    assert not result.ok
    assert result.first_bad_seq == 3


def test_hash_depends_on_every_field():
    from datetime import UTC, datetime

    base = dict(
        seq=1,
        prev_hash=None,
        org_id=ORG,
        actor_user_id=ACTOR,
        action="a.b",
        target_type="t",
        target_id="x",
        metadata={"k": 1},
        ip="1.2.3.4",
        created_at=datetime(2026, 12, 3, tzinfo=UTC),
    )
    h = compute_hash(**base)
    for field, value in (("seq", 2), ("prev_hash", "f" * 64), ("action", "a.c"), ("metadata", {"k": 2})):
        assert compute_hash(**{**base, field: value}) != h


@pytest.mark.parametrize("bad", ["Login", "login", "auth login", "auth.", ".x", "a.b.c.d.e"])
async def test_action_names_are_validated(db_session, bad):
    with pytest.raises(ValueError):
        await record_audit(db_session, actor_user_id=None, org_id=None, action=bad)


# ---------------------------------------------------------------------------
# Append-only
# ---------------------------------------------------------------------------


async def test_orm_update_of_a_row_is_refused(db_session):
    rows = await _three_rows(db_session)
    rows[0].action = "test.edited"
    with pytest.raises(AuditLogImmutableError):
        await db_session.flush()
    await db_session.rollback()


async def test_orm_delete_of_a_row_is_refused(db_session):
    rows = await _three_rows(db_session)
    await db_session.delete(rows[0])
    with pytest.raises(AuditLogImmutableError):
        await db_session.flush()
    await db_session.rollback()


async def test_update_and_delete_statements_are_refused(db_session):
    await _three_rows(db_session)
    with pytest.raises(AuditLogImmutableError):
        await db_session.execute(update(PlatformAuditLog).values(action="test.x"))
    with pytest.raises(AuditLogImmutableError):
        await db_session.execute(delete(PlatformAuditLog))


async def test_deleting_the_org_keeps_its_audit_rows(db_session):
    """org_id has no FK and no cascade: the trail outlives the org."""
    org = Organization(id=uuid.uuid4(), name="Doomed", slug=f"doomed-{uuid.uuid4().hex[:6]}")
    db_session.add(org)
    await db_session.flush()
    await record_audit(db_session, actor_user_id=None, org_id=org.id, action="org.created")
    await db_session.commit()

    await db_session.execute(delete(Organization).where(Organization.id == org.id))
    await db_session.commit()

    remaining = (await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.org_id == org.id))).scalars()
    assert len(remaining.all()) == 1
    assert not PlatformAuditLog.__table__.c.org_id.foreign_keys


# ---------------------------------------------------------------------------
# Event outbox
# ---------------------------------------------------------------------------


async def test_emit_event_writes_in_the_callers_transaction(db_session):
    book_id = uuid.uuid4()
    event = await emit_event(db_session, ORG, "book.created", {"book_id": book_id})
    assert event.id is not None
    assert event.payload == {"book_id": str(book_id)}
    assert event.dispatched_at is None
    await db_session.commit()
    stored = (await db_session.execute(select(PlatformEvent))).scalars().all()
    assert [(e.org_id, e.event_type) for e in stored] == [(ORG, "book.created")]


async def test_rolled_back_change_leaves_no_event(db_session):
    await emit_event(db_session, ORG, "chapter.saved", {})
    await db_session.rollback()
    assert (await db_session.execute(select(PlatformEvent))).scalars().all() == []


@pytest.mark.parametrize("bad_type", ["", "BookCreated", "book", "book created"])
async def test_event_type_is_validated(db_session, bad_type):
    with pytest.raises(ValueError):
        await emit_event(db_session, ORG, bad_type, {})


async def test_event_requires_org_and_bounded_payload(db_session):
    with pytest.raises(ValueError):
        await emit_event(db_session, None, "book.created", {})  # type: ignore[arg-type]
    with pytest.raises(ValueError, match="64 KiB"):
        await emit_event(db_session, ORG, "book.created", {"blob": "x" * 70_000})


# ---------------------------------------------------------------------------
# The call sites P-00 wired
# ---------------------------------------------------------------------------


async def _actions(db) -> list[str]:
    db.expire_all()
    return [r.action for r in (await db.execute(select(PlatformAuditLog).order_by(PlatformAuditLog.seq))).scalars()]


async def test_login_and_logout_are_audited(client, db_session):
    reg = await client.post(
        "/api/v1/auth/register",
        json={"email": "audit@example.com", "password": "Sup3r-secret-pw!", "name": "Audit", "org_name": "Audit Org"},
    )
    assert reg.status_code in (200, 201), reg.text
    login = await client.post("/api/v1/auth/login", json={"email": "audit@example.com", "password": "Sup3r-secret-pw!"})
    assert login.status_code == 200, login.text
    body = login.json()
    tokens = body.get("tokens") or body
    out = await client.post("/api/v1/auth/logout", json={"refresh_token": tokens["refresh_token"]})
    assert out.status_code in (200, 204), out.text

    actions = await _actions(db_session)
    assert "auth.login" in actions
    assert actions[-1] == "auth.logout"
    login_row = (
        await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "auth.login"))
    ).scalar_one()
    assert login_row.org_id is not None and login_row.actor_user_id is not None
    assert (await verify_chain(db_session)).ok


async def test_session_revoke_is_audited(client, db_session, org_a):
    from datetime import UTC, datetime, timedelta

    from app.models.user import UserSession

    other = UserSession(id=uuid.uuid4(), user_id=org_a.user_id, expires_at=datetime.now(UTC) + timedelta(days=1))
    db_session.add(other)
    await db_session.commit()

    resp = await client.delete(f"/api/v1/settings/security/sessions/{other.id}", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    row = (
        await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "session.revoked"))
    ).scalar_one()
    assert row.target_id == str(other.id)
    assert row.org_id == org_a.org_id
    assert row.actor_user_id == org_a.user_id


async def test_role_change_is_audited(db_session, org_a):
    from app.models.user import User
    from app.modules.users.service import UserService

    member = User(
        id=uuid.uuid4(),
        org_id=org_a.org_id,
        email="member@org-a.test",
        password_hash="x",
        name="Member",
        role="viewer",
        is_active=True,
    )
    db_session.add(member)
    await db_session.flush()
    owner = {"user_id": org_a.user_id, "org_id": org_a.org_id, "role": "owner"}
    await UserService.change_member_role(db_session, org_a.org_id, member.id, "editor", owner)
    row = (
        await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "member.role_changed"))
    ).scalar_one()
    assert row.metadata_ == {"new_role": "editor"}
    assert row.target_id == str(member.id)


async def test_emergency_stop_is_audited(db_session, org_a, monkeypatch):
    from app.modules.agent_system import governance

    async def _no_revoke(ids):
        return 0

    monkeypatch.setattr(governance, "revoke_queued_work", _no_revoke)
    await governance.emergency_stop(db_session, org_a.org_id, org_a.user_id, ip_address="198.51.100.1")
    row = (
        await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "agents.emergency_stop"))
    ).scalar_one()
    assert row.org_id == org_a.org_id
    assert row.ip == "198.51.100.1"
