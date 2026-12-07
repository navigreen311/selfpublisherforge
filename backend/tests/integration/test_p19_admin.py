"""P-19 / T-044 — the admin panel reads and writes real data.

On main: feature flags returned [] and echoed writes; activity was always
[]; invite and reset-password only logged; the billing overview always said
"free"; the org list always said "free"; usage was zeros; and the invite and
billing endpoints read ``current_user.organization_id`` off a dict (500).
Every endpoint is platform-admin only: an org owner/admin gets 403.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
import pytest_asyncio
from sqlalchemy import select, update

from app.config import get_settings
from app.core.audit import record_audit
from app.models.organization import Organization
from app.models.project import Project, ProjectType
from app.models.user import User
from app.modules.auth.utils import generate_token_hash
from app.modules.billing import feature_flags
from app.modules.billing.models import FeatureFlagOverride, Invoice

ADMIN = f"{get_settings().API_V1_PREFIX}/admin"


@pytest_asyncio.fixture
async def platform_admin(db_session, org_a):
    """org_a's owner, promoted to platform administrator."""
    await db_session.execute(update(User).where(User.id == org_a.user_id).values(is_platform_admin=True))
    await db_session.commit()
    return org_a


# ---------------------------------------------------------------------------
# Authorization: platform admin vs org admin
# ---------------------------------------------------------------------------


ADMIN_READS = [
    "/feature-flags",
    "/activity",
    "/organizations",
    "/stats",
    "/users",
    "/billing",
    "/billing/usage",
    "/billing/invoices",
]


@pytest.mark.asyncio
@pytest.mark.parametrize("path", ADMIN_READS)
async def test_org_owner_is_refused_platform_admin_is_allowed(client, platform_admin, org_b, path):
    """org_b's owner (an org admin, not a platform admin) gets 403; the platform admin gets 200."""
    refused = await client.get(f"{ADMIN}{path}", headers=org_b.headers)
    assert refused.status_code == 403, refused.text
    allowed = await client.get(f"{ADMIN}{path}", headers=platform_admin.headers)
    assert allowed.status_code == 200, allowed.text


@pytest.mark.asyncio
async def test_org_owner_cannot_write_flags_or_read_another_orgs_billing(client, platform_admin, org_b):
    assert (
        await client.post(f"{ADMIN}/feature-flags", json={"key": "x-flag"}, headers=org_b.headers)
    ).status_code == 403
    assert (
        await client.put(
            f"{ADMIN}/feature-flags/ai-generation/orgs/{org_b.org_id}", json={"enabled": False}, headers=org_b.headers
        )
    ).status_code == 403
    assert (
        await client.get(f"{ADMIN}/billing", params={"org_id": str(platform_admin.org_id)}, headers=org_b.headers)
    ).status_code == 403
    # The platform admin (in org A) can read org B's billing.
    resp = await client.get(f"{ADMIN}/billing", params={"org_id": str(org_b.org_id)}, headers=platform_admin.headers)
    assert resp.status_code == 200
    assert resp.json()["org_id"] == str(org_b.org_id)


# ---------------------------------------------------------------------------
# Feature flags: CRUD and per-org overrides
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_feature_flag_crud(client, platform_admin):
    h = platform_admin.headers
    created = await client.post(
        f"{ADMIN}/feature-flags", json={"key": "new-editor", "enabled": True, "description": "Beta editor"}, headers=h
    )
    assert created.status_code == 201, created.text
    assert created.json()["key"] == "new-editor"
    assert created.json()["persisted"] is True

    dup = await client.post(f"{ADMIN}/feature-flags", json={"key": "new-editor"}, headers=h)
    assert dup.status_code == 409

    listed = {f["key"]: f for f in (await client.get(f"{ADMIN}/feature-flags", headers=h)).json()["flags"]}
    assert listed["new-editor"]["enabled"] is True
    assert listed["new-editor"]["description"] == "Beta editor"

    updated = await client.put(f"{ADMIN}/feature-flags/new-editor", json={"enabled": False}, headers=h)
    assert updated.status_code == 200
    assert updated.json()["enabled"] is False
    assert updated.json()["description"] == "Beta editor"  # unchanged when omitted

    assert (
        await client.put(f"{ADMIN}/feature-flags/no-such-flag", json={"enabled": True}, headers=h)
    ).status_code == 404
    assert (await client.post(f"{ADMIN}/feature-flags", json={"key": "Bad Key!"}, headers=h)).status_code == 422

    deleted = await client.delete(f"{ADMIN}/feature-flags/new-editor", headers=h)
    assert deleted.status_code == 200
    listed = {f["key"] for f in (await client.get(f"{ADMIN}/feature-flags", headers=h)).json()["flags"]}
    assert "new-editor" not in listed
    assert (await client.delete(f"{ADMIN}/feature-flags/new-editor", headers=h)).status_code == 404


@pytest.mark.asyncio
async def test_per_org_override_two_orgs(client, db_session, platform_admin, org_b):
    h = platform_admin.headers
    await client.post(f"{ADMIN}/feature-flags", json={"key": "beta-export", "enabled": False}, headers=h)

    resp = await client.put(f"{ADMIN}/feature-flags/beta-export/orgs/{org_b.org_id}", json={"enabled": True}, headers=h)
    assert resp.status_code == 200, resp.text
    assert resp.json()["overrides"] == {str(org_b.org_id): True}

    # Org B gets the override; org A falls back to the global value.
    assert await feature_flags.is_feature_enabled(db_session, "beta-export", org_b.org_id) is True
    assert await feature_flags.is_feature_enabled(db_session, "beta-export", platform_admin.org_id) is False
    assert await feature_flags.is_feature_enabled(db_session, "beta-export") is False

    # The override row belongs to org B only: org A's tenant context cannot read it.
    from app.core.tenant import tenant_context

    with tenant_context(platform_admin.org_id):
        rows = (await db_session.execute(select(FeatureFlagOverride))).scalars().all()
    assert rows == []

    # The org detail shows it as a toggle.
    detail = (await client.get(f"{ADMIN}/organizations/{org_b.org_id}", headers=h)).json()
    assert detail["feature_toggles"] == {"beta-export": True}

    cleared = await client.delete(f"{ADMIN}/feature-flags/beta-export/orgs/{org_b.org_id}", headers=h)
    assert cleared.status_code == 200
    assert cleared.json()["overrides"] == {}
    assert await feature_flags.is_feature_enabled(db_session, "beta-export", org_b.org_id) is False
    assert (await client.delete(f"{ADMIN}/feature-flags/beta-export/orgs/{org_b.org_id}", headers=h)).status_code == 404
    assert (
        await client.put(f"{ADMIN}/feature-flags/beta-export/orgs/{uuid.uuid4()}", json={"enabled": True}, headers=h)
    ).status_code == 404


@pytest.mark.asyncio
async def test_known_flag_defaults_and_org_patch_toggles(client, db_session, platform_admin, org_b):
    h = platform_admin.headers
    # A code-known flag resolves to its default before anyone writes it.
    assert await feature_flags.is_feature_enabled(db_session, "ai-generation", org_b.org_id) is True
    assert await feature_flags.is_feature_enabled(db_session, "never-heard-of-it") is False

    resp = await client.patch(
        f"{ADMIN}/organizations/{org_b.org_id}", json={"feature_toggles": {"ai-generation": False}}, headers=h
    )
    assert resp.status_code == 200, resp.text
    assert await feature_flags.is_feature_enabled(db_session, "ai-generation", org_b.org_id) is False
    assert await feature_flags.is_feature_enabled(db_session, "ai-generation", platform_admin.org_id) is True

    await client.patch(
        f"{ADMIN}/organizations/{org_b.org_id}", json={"feature_toggles": {"ai-generation": None}}, headers=h
    )
    assert await feature_flags.is_feature_enabled(db_session, "ai-generation", org_b.org_id) is True


# ---------------------------------------------------------------------------
# Activity: the platform audit log
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_activity_reads_audit_rows_with_filters(client, db_session, platform_admin, org_b):
    await record_audit(
        db_session, actor_user_id=org_b.user_id, org_id=org_b.org_id, action="auth.login", target_type="user_session"
    )
    await record_audit(
        db_session,
        actor_user_id=platform_admin.user_id,
        org_id=platform_admin.org_id,
        action="auth.logout",
        target_type="user_session",
    )
    await record_audit(db_session, actor_user_id=None, org_id=org_b.org_id, action="webhook.created")
    await db_session.commit()
    h = platform_admin.headers

    everything = (await client.get(f"{ADMIN}/activity", headers=h)).json()
    assert everything["total"] == 3
    newest = everything["activities"][0]
    assert newest["action"] == "webhook.created"
    assert newest["user_name"] == "System"

    only_b = (await client.get(f"{ADMIN}/activity", params={"org_id": str(org_b.org_id)}, headers=h)).json()
    assert {a["action"] for a in only_b["activities"]} == {"auth.login", "webhook.created"}
    login = next(a for a in only_b["activities"] if a["action"] == "auth.login")
    assert login["user_email"] == org_b.user.email
    assert login["resource_type"] == "user_session"

    auth = (await client.get(f"{ADMIN}/activity", params={"action": "auth."}, headers=h)).json()
    assert auth["total"] == 2
    exact = (await client.get(f"{ADMIN}/activity", params={"action": "auth.login"}, headers=h)).json()
    assert exact["total"] == 1
    by_actor = (
        await client.get(f"{ADMIN}/activity", params={"actor_user_id": str(platform_admin.user_id)}, headers=h)
    ).json()
    assert [a["action"] for a in by_actor["activities"]] == ["auth.logout"]
    future = (datetime.now(UTC) + timedelta(days=1)).isoformat()
    assert (await client.get(f"{ADMIN}/activity", params={"from_date": future}, headers=h)).json()["total"] == 0
    page = (await client.get(f"{ADMIN}/activity", params={"limit": 1, "offset": 1}, headers=h)).json()
    assert page["total"] == 3 and len(page["activities"]) == 1


@pytest.mark.asyncio
async def test_admin_actions_are_audited(client, platform_admin):
    h = platform_admin.headers
    await client.put(f"{ADMIN}/feature-flags/ai-generation", json={"enabled": False}, headers=h)
    acts = (await client.get(f"{ADMIN}/activity", params={"action": "admin."}, headers=h)).json()["activities"]
    assert [a["action"] for a in acts] == ["admin.feature_flag_updated"]
    assert acts[0]["user_id"] == str(platform_admin.user_id)
    assert acts[0]["resource_id"] == "ai-generation"


# ---------------------------------------------------------------------------
# Invite and reset password call the real flows
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_invite_calls_the_team_invitation_flow(client, platform_admin, org_b):
    calls = []

    async def create_invitation(db, org_id, email, role, actor):  # P-04's signature
        calls.append((org_id, email, role, actor["user_id"]))
        return type("Inv", (), {"id": uuid.uuid4()})()

    with patch("app.modules.organization.service.create_invitation", create_invitation):
        resp = await client.post(
            f"{ADMIN}/users/invite",
            json={"email": "new@writer.test", "role": "editor", "org_id": str(org_b.org_id)},
            headers=platform_admin.headers,
        )
    assert resp.status_code == 200, resp.text
    assert calls == [(org_b.org_id, "new@writer.test", "editor", platform_admin.user_id)]
    acts = (
        await client.get(f"{ADMIN}/activity", params={"action": "admin.user_invited"}, headers=platform_admin.headers)
    ).json()
    assert acts["total"] == 1


@pytest.mark.asyncio
async def test_invite_refuses_honestly_without_the_invitation_flow(client, platform_admin):
    async def create_invitation(db, org_id, email, role="member"):  # the placeholder: stores nothing
        raise AssertionError("must not be called")

    with patch("app.modules.organization.service.create_invitation", create_invitation):
        resp = await client.post(
            f"{ADMIN}/users/invite", json={"email": "new@writer.test", "role": "editor"}, headers=platform_admin.headers
        )
    assert resp.status_code == 503
    assert "INVITATIONS_UNAVAILABLE" in resp.text


@pytest.mark.asyncio
async def test_invite_validates_role_and_org(client, platform_admin):
    h = platform_admin.headers
    bad_role = await client.post(f"{ADMIN}/users/invite", json={"email": "a@b.test", "role": "owner"}, headers=h)
    assert bad_role.status_code == 422
    no_org = await client.post(
        f"{ADMIN}/users/invite", json={"email": "a@b.test", "role": "editor", "org_id": str(uuid.uuid4())}, headers=h
    )
    assert no_org.status_code == 404


@pytest.mark.asyncio
async def test_reset_password_starts_the_real_reset_flow(client, db_session, platform_admin, org_b):
    target_id, target_email = org_b.user_id, org_b.user.email
    with patch("app.modules.notifications.email.send_transactional_email", return_value=True) as send:
        resp = await client.post(f"{ADMIN}/users/{target_id}/reset-password", headers=platform_admin.headers)
    assert resp.status_code == 200, resp.text
    send.assert_called_once()
    kwargs = send.call_args.kwargs
    assert kwargs["to_email"] == target_email
    assert kwargs["template_name"] == "password_reset"
    raw_token = kwargs["context"]["reset_url"].split("token=")[1]

    db_session.expire_all()
    user = (await db_session.execute(select(User).where(User.id == target_id))).scalar_one()
    # Stored hashed, usable for /auth/reset-password, never the raw token.
    assert user.password_reset_token == generate_token_hash(raw_token)
    assert user.password_reset_token != raw_token
    assert raw_token not in resp.text

    missing = await client.post(f"{ADMIN}/users/{uuid.uuid4()}/reset-password", headers=platform_admin.headers)
    assert missing.status_code == 404


# ---------------------------------------------------------------------------
# Billing overview, usage, organizations
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_billing_overview_reflects_plan_subscription_and_usage(client, db_session, platform_admin, org_b):
    period_end = datetime.now(UTC) + timedelta(days=20)
    await db_session.execute(
        update(Organization)
        .where(Organization.id == org_b.org_id)
        .values(
            plan_tier="pro",
            subscription_status="active",
            stripe_customer_id="cus_b",
            stripe_subscription_id="sub_b",
            current_period_end=period_end,
        )
    )
    db_session.add(Project(org_id=org_b.org_id, title="B book", type=ProjectType.BOOK))
    db_session.add(Invoice(org_id=org_b.org_id, amount=79, currency="USD", status="paid"))
    await db_session.commit()

    resp = await client.get(f"{ADMIN}/billing", params={"org_id": str(org_b.org_id)}, headers=platform_admin.headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["plan_tier"] == "pro"
    assert data["plan_name"] == "Pro"
    assert data["plan_price"] == 79.0
    assert data["subscription_status"] == "active"
    assert data["stripe_subscription_id"] == "sub_b"
    assert data["next_billing"] is not None
    assert data["usage"]["projects"]["used"] == 1
    assert data["usage"]["projects"]["limit"] == 25
    assert len(data["invoices"]) == 1 and data["invoices"][0]["amount"] == 79.0

    # The platform admin's own org (no override param) is still free with no usage.
    own = (await client.get(f"{ADMIN}/billing", headers=platform_admin.headers)).json()
    assert own["plan_tier"] == "free" and own["usage"]["projects"]["used"] == 0

    usage = (
        await client.get(f"{ADMIN}/billing/usage", params={"org_id": str(org_b.org_id)}, headers=platform_admin.headers)
    ).json()
    assert usage["projects"]["used"] == 1 and usage["plan_tier"] == "pro"


@pytest.mark.asyncio
async def test_organizations_show_real_plan_tier_and_counts(client, db_session, platform_admin, org_b):
    await db_session.execute(update(Organization).where(Organization.id == org_b.org_id).values(plan_tier="business"))
    db_session.add(Project(org_id=org_b.org_id, title="B1", type=ProjectType.BOOK))
    await db_session.commit()

    orgs = {o["id"]: o for o in (await client.get(f"{ADMIN}/organizations", headers=platform_admin.headers)).json()}
    assert orgs[str(org_b.org_id)]["plan_tier"] == "business"
    assert orgs[str(org_b.org_id)]["projects_count"] == 1
    assert orgs[str(platform_admin.org_id)]["plan_tier"] == "free"
    assert orgs[str(platform_admin.org_id)]["projects_count"] == 0
