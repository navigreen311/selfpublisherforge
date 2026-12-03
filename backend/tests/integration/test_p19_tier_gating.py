"""P-19 / T-042 — app-wide tier gating (core/tier_guard.enforce).

Every test that expects gating turns TIER_ENFORCEMENT on for itself: the
setting is off under ENVIRONMENT=test so the rest of the suite is not gated.
On main ``enforce`` was a no-op, so every "gets 402" assertion here failed.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from fastapi import FastAPI
from sqlalchemy import update
from starlette.requests import Request

from app.config import get_settings
from app.core import tier_guard
from app.database import get_db
from app.models.organization import Organization
from app.schemas.common import PlanTier

API = get_settings().API_V1_PREFIX

PRO_ROUTE = f"{API}/pricing/rules"  # pricing-automation: PRO
FREE_ROUTE = f"{API}/agents"  # agents: FREE
BUSINESS_ROUTE = f"{API}/portfolio"  # portfolio-economics: BUSINESS


@pytest.fixture
def enforcement_on(monkeypatch):
    monkeypatch.setattr(get_settings(), "TIER_ENFORCEMENT", True)
    assert get_settings().tier_enforcement_enabled is True


async def _assert_gate_active(client, tenant) -> None:
    """Anchor for the "not gated" tests: prove the gate is on for this caller
    first, so a pass below means "exempt", not "nothing is enforced"."""
    resp = await client.get(PRO_ROUTE, headers=tenant.headers)
    assert resp.status_code == 402, resp.text


async def _set_plan(db, org_id: uuid.UUID, tier: str) -> None:
    await db.execute(update(Organization).where(Organization.id == org_id).values(plan_tier=tier))
    await db.commit()


# ---------------------------------------------------------------------------
# HTTP behaviour
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_free_org_gets_402_on_a_pro_module(client, org_a, enforcement_on):
    resp = await client.get(PRO_ROUTE, headers=org_a.headers)
    assert resp.status_code == 402, resp.text
    body = resp.json()
    text = str(body)
    assert "PLAN_UPGRADE_REQUIRED" in text
    assert "pricing-automation" in text
    assert "pro" in text.lower()
    assert "/settings/billing" in text


@pytest.mark.asyncio
async def test_free_org_gets_200_on_a_free_module(client, org_a, enforcement_on):
    await _assert_gate_active(client, org_a)
    resp = await client.get(FREE_ROUTE, headers=org_a.headers)
    assert resp.status_code == 200, resp.text


@pytest.mark.asyncio
async def test_pro_org_passes_the_pro_module(client, db_session, org_a, enforcement_on):
    await _assert_gate_active(client, org_a)
    await _set_plan(db_session, org_a.org_id, "pro")
    resp = await client.get(PRO_ROUTE, headers=org_a.headers)
    assert resp.status_code != 402, resp.text


@pytest.mark.asyncio
async def test_pro_org_still_gated_from_a_business_module(client, db_session, org_a, enforcement_on):
    await _set_plan(db_session, org_a.org_id, "pro")
    resp = await client.get(BUSINESS_ROUTE, headers=org_a.headers)
    assert resp.status_code == 402, resp.text
    assert "portfolio-economics" in resp.text


@pytest.mark.asyncio
async def test_plan_is_the_callers_org_not_another_orgs(client, db_session, org_a, org_b, enforcement_on):
    """Two orgs, one route: org A (pro) passes, org B (free) is refused."""
    await _set_plan(db_session, org_a.org_id, "pro")
    assert (await client.get(PRO_ROUTE, headers=org_a.headers)).status_code != 402
    assert (await client.get(PRO_ROUTE, headers=org_b.headers)).status_code == 402


@pytest.mark.asyncio
async def test_unauthenticated_request_gets_401_not_402(client, org_a, enforcement_on):
    """Gating an anonymous caller would turn 'sign in' into 'upgrade'."""
    await _assert_gate_active(client, org_a)
    resp = await client.get(PRO_ROUTE)
    assert resp.status_code == 401


@pytest.mark.asyncio
async def test_forged_token_is_not_given_a_plan(client, org_a, enforcement_on):
    await _assert_gate_active(client, org_a)
    resp = await client.get(PRO_ROUTE, headers={"Authorization": "Bearer not-a-token"})
    assert resp.status_code == 401


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("method", "path"),
    [
        ("get", "/health"),
        ("get", f"{API}/health"),
        ("get", f"{API}/billing/plans"),
        ("get", f"{API}/billing/subscription"),
        ("get", f"{API}/billing/usage"),
        ("get", f"{API}/settings/security"),
        ("get", f"{API}/projects"),
        ("get", f"{API}/auth/me"),
    ],
)
async def test_public_auth_health_billing_settings_core_never_gated(client, org_a, enforcement_on, method, path):
    await _assert_gate_active(client, org_a)
    resp = await getattr(client, method)(path, headers=org_a.headers)
    assert resp.status_code != 402, f"{path} -> {resp.status_code} {resp.text}"


@pytest.mark.asyncio
async def test_login_route_is_never_gated(client, org_a, enforcement_on):
    await _assert_gate_active(client, org_a)
    resp = await client.post(f"{API}/auth/login", json={"email": "nobody@example.com", "password": "wrong-pass-123"})
    assert resp.status_code != 402


@pytest.mark.asyncio
async def test_enforcement_off_is_a_no_op(client, org_a, monkeypatch):
    monkeypatch.setattr(get_settings(), "TIER_ENFORCEMENT", True)
    await _assert_gate_active(client, org_a)
    monkeypatch.setattr(get_settings(), "TIER_ENFORCEMENT", False)
    resp = await client.get(PRO_ROUTE, headers=org_a.headers)
    assert resp.status_code != 402
    # Unset under ENVIRONMENT=test means off, so the rest of the suite runs ungated.
    monkeypatch.setattr(get_settings(), "TIER_ENFORCEMENT", None)
    assert get_settings().tier_enforcement_enabled is False
    assert (await client.get(PRO_ROUTE, headers=org_a.headers)).status_code != 402


# ---------------------------------------------------------------------------
# Path -> module map
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("path", "slug"),
    [
        (f"{API}/pricing/rules", "pricing-automation"),
        (f"{API}/competitors/analyze", "competitor-finder"),
        (f"{API}/marketing/launch-plans", "marketing"),
        (f"{API}/ads/campaigns", "advertising"),
        (f"{API}/reviews/book/1", "review-intelligence"),
        (f"{API}/analytics/dashboard", "analytics"),
        (f"{API}/portfolio/backlist", "portfolio-economics"),
        (f"{API}/audience/analyze", "portfolio-economics"),
        (f"{API}/covers/templates", "cover-design"),
        (f"{API}/extension/clip", "chrome-extension"),
        (f"{API}/publishing/validate/ebook", "kdp-validation"),
        (f"{API}/publishing/exports", "publishing-ops"),
        (f"{API}/books/3f1c9a52-6a43-4c55-9d0e-2b7f5a1e8c11/metadata", "publishing-ops"),
        (f"{API}/style-profiles", "style-cloning"),
        (f"{API}/pipelines/x", "production-pipeline"),
        (f"{API}/product-page/blurbs", "product-page"),
        (f"{API}/agents", "agents"),
    ],
)
def test_module_for_path(path, slug):
    assert tier_guard.module_for_path(path) == slug


@pytest.mark.parametrize(
    "path",
    [
        "/health",
        "/metrics",
        f"{API}/health/ready",
        f"{API}/auth/login",
        f"{API}/billing/webhook",
        f"{API}/settings/api-keys",
        f"{API}/admin/users",
        f"{API}/public/reviews/widget.js",
        f"{API}/projects",
        f"{API}/books/3f1c9a52-6a43-4c55-9d0e-2b7f5a1e8c11",  # writing (FREE) is not publishing metadata
        f"{API}/pricingx",  # prefix match is per path segment
        f"{API}/ws/projects",
    ],
)
def test_ungated_paths(path):
    slug = tier_guard.module_for_path(path)
    assert slug is None or tier_guard.MODULE_TIERS[slug] == PlanTier.FREE


def test_every_mapped_slug_is_a_known_module():
    for _pattern, slug in tier_guard.MODULE_PATHS:
        assert slug in tier_guard.MODULE_TIERS


def test_never_gated_wins_over_a_mapping():
    assert tier_guard.module_for_path(f"{API}/billing/usage") is None
    assert tier_guard.module_for_path(f"{API}/settings/webhooks") is None


# ---------------------------------------------------------------------------
# Per-request cache
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_plan_is_looked_up_once_per_request(db_session, org_a, enforcement_on):
    app = FastAPI()

    async def _db():
        yield db_session

    app.dependency_overrides[get_db] = _db
    request = Request(
        {
            "type": "http",
            "method": "GET",
            "path": PRO_ROUTE,
            "raw_path": PRO_ROUTE.encode(),
            "query_string": b"",
            "headers": [(b"authorization", f"Bearer {org_a.token}".encode())],
            "app": app,
        }
    )
    from app.core import dependencies

    real = dependencies.resolve_principal
    with patch.object(dependencies, "resolve_principal", side_effect=real) as spy:
        for _ in range(3):
            with pytest.raises(Exception) as exc_info:
                await tier_guard.enforce(request)
            assert getattr(exc_info.value, "status_code", None) == 402
    assert spy.call_count == 1
