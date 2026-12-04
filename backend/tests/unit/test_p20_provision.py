"""P-20 (T-050): provisioning commands in scripts/provision.py.

These tests deliberately do NOT use the ``tenant_bypass`` fixture around the
calls under test: the commands must open their own bypass (loading an
Organization loads tenant-table relationships). Assertions that read tenant
data open an explicit bypass themselves.
"""

from __future__ import annotations

import argparse
import io
import uuid

import pytest
from scripts.provision import (
    ProvisioningError,
    build_parser,
    create_org_with_owner,
    list_platform_admins,
    run,
    set_platform_admin,
)
from sqlalchemy import func, select

from app.core.security import verify_password
from app.core.tenant import tenant_bypass
from app.models.organization import Organization, PlanTier
from app.models.platform import PlatformAuditLog
from app.models.user import User, UserRole
from app.modules.auth.utils import generate_token_hash

STRONG_PASSWORD = "correct-horse-battery-staple"  # test fixture value, not a credential


async def _count(db, model, *where) -> int:
    with tenant_bypass(reason="test assertion"):
        stmt = select(func.count()).select_from(model)
        for clause in where:
            stmt = stmt.where(clause)
        return int((await db.execute(stmt)).scalar_one())


async def _audit_actions(db) -> list[str]:
    rows = await db.execute(select(PlatformAuditLog.action).order_by(PlatformAuditLog.seq))
    return list(rows.scalars().all())


async def _make_org_with_member(db, *, slug: str, email: str, role: UserRole = UserRole.WRITER) -> User:
    with tenant_bypass(reason="test setup"):
        org = Organization(id=uuid.uuid4(), name=slug.title(), slug=slug)
        db.add(org)
        await db.flush()
        user = User(
            id=uuid.uuid4(),
            org_id=org.id,
            email=email,
            name="Existing Member",
            password_hash="not-a-real-hash",
            role=role,
        )
        db.add(user)
        await db.flush()
        return user


# ---------------------------------------------------------------------------
# create-org
# ---------------------------------------------------------------------------


async def test_create_org_creates_org_owner_reset_link_and_audit(db_session):
    res = await create_org_with_owner(
        db_session,
        org_name="Acme Press",
        org_slug="acme-press",
        owner_email="Owner@Acme.Example",
        owner_name="Ada Owner",
        plan_tier=PlanTier.PRO,
    )
    await db_session.commit()

    assert res.org_created and res.owner_created and not res.owner_promoted
    assert res.reset_token, "a new owner without a piped password gets a one-time reset token"

    with tenant_bypass(reason="test assertion"):
        org = (await db_session.execute(select(Organization).where(Organization.slug == "acme-press"))).scalar_one()
        owner = (await db_session.execute(select(User).where(User.id == res.owner_id))).scalar_one()
    assert org.id == res.org_id
    assert org.name == "Acme Press"
    assert org.plan_tier == PlanTier.PRO
    assert owner.org_id == org.id
    assert owner.email == "owner@acme.example"
    assert owner.role == UserRole.OWNER
    assert owner.is_platform_admin is False
    # Only the hash is stored; the raw token is what the operator hands over.
    assert owner.password_reset_token == generate_token_hash(res.reset_token)
    assert owner.password_reset_token != res.reset_token
    assert owner.password_reset_expires is not None

    assert await _audit_actions(db_session) == ["provision.org_created", "provision.owner_created"]


async def test_create_org_is_idempotent(db_session):
    kwargs = {
        "org_name": "Acme Press",
        "org_slug": "acme-press",
        "owner_email": "owner@acme.example",
        "owner_name": "Ada Owner",
    }
    first = await create_org_with_owner(db_session, **kwargs)
    await db_session.commit()
    second = await create_org_with_owner(db_session, **kwargs)
    await db_session.commit()

    assert first.changed
    assert not second.changed
    assert second.org_id == first.org_id
    assert second.owner_id == first.owner_id
    assert second.reset_token is None, "a re-run must not mint a second reset link"
    assert await _count(db_session, Organization, Organization.slug == "acme-press") == 1
    assert await _count(db_session, User, User.email == "owner@acme.example") == 1
    assert len(await _audit_actions(db_session)) == 2, "a no-op re-run writes no audit rows"


async def test_create_org_rerun_matches_email_case_insensitively(db_session):
    await create_org_with_owner(
        db_session, org_name="Acme", org_slug="acme", owner_email="owner@acme.example", owner_name="Ada"
    )
    again = await create_org_with_owner(
        db_session, org_name="Acme", org_slug="acme", owner_email="  OWNER@ACME.EXAMPLE ", owner_name="Ada"
    )
    assert not again.changed
    assert await _count(db_session, User) == 1


async def test_create_org_promotes_existing_member_to_owner(db_session):
    member = await _make_org_with_member(db_session, slug="beta-books", email="writer@beta.example")
    res = await create_org_with_owner(
        db_session,
        org_name="Beta Books",
        org_slug="beta-books",
        owner_email="writer@beta.example",
        owner_name="Whoever",
    )
    await db_session.commit()

    assert not res.org_created and not res.owner_created and res.owner_promoted
    assert res.owner_id == member.id
    assert res.reset_token is None, "an existing user keeps their password"
    await db_session.refresh(member)
    assert member.role == UserRole.OWNER
    assert await _audit_actions(db_session) == ["provision.owner_promoted"]


async def test_create_org_refuses_user_of_another_org(db_session):
    await _make_org_with_member(db_session, slug="other-org", email="taken@example.com")
    with pytest.raises(ProvisioningError, match="another organisation"):
        await create_org_with_owner(
            db_session,
            org_name="New Org",
            org_slug="new-org",
            owner_email="taken@example.com",
            owner_name="Taken",
        )


async def test_create_org_refuses_deactivated_owner(db_session):
    member = await _make_org_with_member(db_session, slug="gamma", email="gone@gamma.example")
    member.is_active = False
    await db_session.flush()
    with pytest.raises(ProvisioningError, match="deactivated"):
        await create_org_with_owner(
            db_session, org_name="Gamma", org_slug="gamma", owner_email="gone@gamma.example", owner_name="Gone"
        )


async def test_create_org_keeps_existing_name_and_plan_and_says_so(db_session):
    await create_org_with_owner(
        db_session,
        org_name="Acme",
        org_slug="acme",
        owner_email="o@acme.example",
        owner_name="O",
        plan_tier=PlanTier.STARTER,
    )
    res = await create_org_with_owner(
        db_session,
        org_name="Acme Renamed",
        org_slug="acme",
        owner_email="o@acme.example",
        owner_name="O",
        plan_tier=PlanTier.ENTERPRISE,
    )
    assert not res.changed
    assert any("name left unchanged" in n for n in res.notes)
    assert any("plan left unchanged" in n for n in res.notes)
    with tenant_bypass(reason="test assertion"):
        org = (await db_session.execute(select(Organization).where(Organization.slug == "acme"))).scalar_one()
    assert org.name == "Acme"
    assert org.plan_tier == PlanTier.STARTER


async def test_create_org_with_password_sets_it_and_issues_no_link(db_session):
    res = await create_org_with_owner(
        db_session,
        org_name="Delta",
        org_slug="delta",
        owner_email="d@delta.example",
        owner_name="D",
        password=STRONG_PASSWORD,
    )
    assert res.reset_token is None
    owner = (await db_session.execute(select(User).where(User.id == res.owner_id))).scalar_one()
    assert verify_password(STRONG_PASSWORD, owner.password_hash)
    assert owner.password_reset_token is None


@pytest.mark.parametrize(
    ("overrides", "message"),
    [
        ({"org_slug": "Bad Slug"}, "slug"),
        ({"org_slug": "-leading"}, "slug"),
        ({"owner_email": "not-an-email"}, "email"),
        ({"org_name": "   "}, "name is empty"),
        ({"password": "short"}, "at least"),
        ({"reset_token_hours": 0}, "at least one hour"),
    ],
)
async def test_create_org_validates_input(db_session, overrides, message):
    kwargs = {
        "org_name": "Valid",
        "org_slug": "valid",
        "owner_email": "v@valid.example",
        "owner_name": "V",
        **overrides,
    }
    with pytest.raises(ProvisioningError, match=message):
        await create_org_with_owner(db_session, **kwargs)
    assert await _count(db_session, Organization) == 0


# ---------------------------------------------------------------------------
# grant-admin / revoke-admin
# ---------------------------------------------------------------------------


async def test_grant_and_revoke_platform_admin_are_idempotent_and_audited(db_session):
    member = await _make_org_with_member(db_session, slug="ops", email="ops@example.com")

    granted = await set_platform_admin(db_session, email="OPS@example.com", grant=True)
    await db_session.commit()
    assert granted.changed and granted.is_platform_admin
    await db_session.refresh(member)
    assert member.is_platform_admin is True
    assert await list_platform_admins(db_session) == ["ops@example.com"]

    again = await set_platform_admin(db_session, email="ops@example.com", grant=True)
    assert not again.changed

    revoked = await set_platform_admin(db_session, email="ops@example.com", grant=False)
    await db_session.commit()
    assert revoked.changed and not revoked.is_platform_admin
    await db_session.refresh(member)
    assert member.is_platform_admin is False
    assert await list_platform_admins(db_session) == []

    revoked_again = await set_platform_admin(db_session, email="ops@example.com", grant=False)
    assert not revoked_again.changed

    assert await _audit_actions(db_session) == ["platform_admin.granted", "platform_admin.revoked"]


async def test_grant_admin_unknown_user_fails(db_session):
    with pytest.raises(ProvisioningError, match="no user"):
        await set_platform_admin(db_session, email="nobody@example.com", grant=True)


async def test_grant_admin_refuses_deactivated_user_but_revoke_works(db_session):
    member = await _make_org_with_member(db_session, slug="eps", email="eps@example.com")
    member.is_platform_admin = True
    member.is_active = False
    await db_session.flush()

    with pytest.raises(ProvisioningError, match="deactivated"):
        await set_platform_admin(db_session, email="eps@example.com", grant=True)
    res = await set_platform_admin(db_session, email="eps@example.com", grant=False)
    assert res.changed


# ---------------------------------------------------------------------------
# Command line (run() with a parsed namespace; no subprocess, same test DB)
# ---------------------------------------------------------------------------


def _parse(*argv: str) -> argparse.Namespace:
    return build_parser().parse_args(list(argv))


async def test_cli_create_org_prints_one_time_link_once(db_session):
    out = io.StringIO()
    args = _parse(
        "create-org",
        "--name",
        "Echo",
        "--slug",
        "echo",
        "--owner-email",
        "e@echo.example",
        "--owner-name",
        "E",
    )
    assert await run(args, db_session, stdin=io.StringIO(""), out=out) == 0
    text = out.getvalue()
    assert "organisation echo: created" in text
    assert "/reset-password?token=" in text

    out2 = io.StringIO()
    assert await run(args, db_session, stdin=io.StringIO(""), out=out2) == 0
    assert "nothing changed" in out2.getvalue()
    assert "reset-password" not in out2.getvalue()


async def test_cli_create_org_password_stdin(db_session):
    out = io.StringIO()
    args = _parse(
        "create-org",
        "--name",
        "Foxtrot",
        "--slug",
        "foxtrot",
        "--owner-email",
        "f@foxtrot.example",
        "--owner-name",
        "F",
        "--password-stdin",
    )
    assert await run(args, db_session, stdin=io.StringIO(STRONG_PASSWORD + "\n"), out=out) == 0
    assert "reset-password" not in out.getvalue()
    owner = (await db_session.execute(select(User).where(User.email == "f@foxtrot.example"))).scalar_one()
    assert verify_password(STRONG_PASSWORD, owner.password_hash)


async def test_cli_password_stdin_empty_is_an_error(db_session):
    args = _parse(
        "create-org",
        "--name",
        "G",
        "--slug",
        "g",
        "--owner-email",
        "g@g.example",
        "--owner-name",
        "G",
        "--password-stdin",
    )
    with pytest.raises(ProvisioningError, match="stdin was empty"):
        await run(args, db_session, stdin=io.StringIO(""), out=io.StringIO())


async def test_cli_admin_commands(db_session):
    await _make_org_with_member(db_session, slug="hotel", email="h@hotel.example")
    await db_session.commit()

    out = io.StringIO()
    assert await run(_parse("grant-admin", "--email", "h@hotel.example"), db_session, stdin=io.StringIO(), out=out) == 0
    assert "is now a platform admin" in out.getvalue()

    out = io.StringIO()
    assert await run(_parse("list-admins"), db_session, stdin=io.StringIO(), out=out) == 0
    assert out.getvalue().strip() == "h@hotel.example"

    out = io.StringIO()
    assert (
        await run(_parse("revoke-admin", "--email", "h@hotel.example"), db_session, stdin=io.StringIO(), out=out) == 0
    )
    assert "is now not a platform admin" in out.getvalue()
    assert "no platform admins remain" in out.getvalue()


def test_parser_never_accepts_a_password_argument():
    """Secrets on the command line land in shell history and `ps`."""
    with pytest.raises(SystemExit):
        build_parser().parse_args(
            [
                "create-org",
                "--name",
                "x",
                "--slug",
                "x",
                "--owner-email",
                "x@x.io",
                "--owner-name",
                "x",
                "--password",
                "p",
            ]
        )
