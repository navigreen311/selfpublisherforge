"""Shared-file preparation for the platform sprint (P-00).

Readiness mount, settings defaults, Celery routes/beat, the public-widget
rate-limit rule, the model barrel, the migration chain and the tier hook.
Each test fails on main, where none of these exist.
"""

from __future__ import annotations

import ast
import pathlib
from unittest.mock import patch

import pytest
from httpx import ASGITransport, AsyncClient

BACKEND = pathlib.Path(__file__).resolve().parents[2]


# ---------------------------------------------------------------------------
# Readiness
# ---------------------------------------------------------------------------


@pytest.mark.parametrize("path", ["/health/ready", "/api/v1/health/ready"])
async def test_readiness_is_mounted_and_checks_db_redis_broker(client, path):
    with (
        patch("app.api.v1.health._check_redis", return_value={"status": "healthy"}),
        patch("app.api.v1.health._check_broker", return_value={"status": "healthy"}),
    ):
        resp = await client.get(path)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["status"] == "ready"
    assert set(body["dependencies"]) == {"database", "redis", "broker"}
    assert body["dependencies"]["database"]["status"] == "healthy"


async def test_readiness_returns_503_when_the_broker_is_down(client):
    with (
        patch("app.api.v1.health._check_redis", return_value={"status": "healthy"}),
        patch("app.api.v1.health._check_broker", return_value={"status": "unhealthy", "error": "refused"}),
    ):
        resp = await client.get("/health/ready")
    assert resp.status_code == 503


async def test_a_hanging_check_times_out_instead_of_hanging_the_probe(client, monkeypatch):
    import asyncio

    from app.api.v1 import health

    async def hang():
        await asyncio.sleep(30)
        return {"status": "healthy"}

    monkeypatch.setattr(health, "READINESS_CHECK_TIMEOUT_SECONDS", 0.1)
    with (
        patch("app.api.v1.health._check_redis", side_effect=hang),
        patch("app.api.v1.health._check_broker", return_value={"status": "healthy"}),
    ):
        resp = await asyncio.wait_for(client.get("/health/ready"), timeout=5)
    assert resp.status_code == 503
    assert "timed out" in resp.text


async def test_broker_check_skips_non_redis_brokers(monkeypatch):
    from app.api.v1 import health
    from app.config import get_settings

    monkeypatch.setattr(get_settings(), "CELERY_BROKER_URL", "amqp://guest@localhost//")
    assert (await health._check_broker())["status"] == "unknown"


async def test_liveness_is_unchanged(client):
    resp = await client.get("/health")
    assert resp.status_code == 200
    assert resp.json()["status"] == "healthy"


# ---------------------------------------------------------------------------
# Settings
# ---------------------------------------------------------------------------


def test_platform_settings_have_safe_defaults():
    from app.config import Settings

    s = Settings(ENVIRONMENT="development")
    assert s.SAFE_FETCH_ALLOW_PRIVATE is False
    assert s.WEBHOOK_MAX_ATTEMPTS > 0 and s.WEBHOOK_TIMEOUT_SECONDS > 0
    assert s.PUBLIC_WIDGET_RATE_LIMIT == "60/60"
    assert s.QUIET_HOURS_DEFAULT_TZ == "UTC"
    assert s.PROOF_VENDOR == "mock"
    assert s.PRIVACY_EXPORT_TTL_HOURS > 0
    assert s.IMAGE_PROVIDER
    assert s.DEFAULT_LLM_MODEL == "claude-sonnet-5-5"
    assert s.FEATURE_FLAGS_SOURCE in ("db", "env")


def test_tier_enforcement_is_on_except_under_test_unless_enabled():
    from app.config import Settings

    assert Settings(ENVIRONMENT="development").tier_enforcement_enabled is True
    assert Settings(ENVIRONMENT="test").tier_enforcement_enabled is False
    assert Settings(ENVIRONMENT="test", TIER_ENFORCEMENT=True).tier_enforcement_enabled is True


# ---------------------------------------------------------------------------
# Tier hook
# ---------------------------------------------------------------------------


async def test_every_route_passes_through_tier_guard_enforce(client, org_a):
    calls = []

    async def spy(connection):
        calls.append(connection.url.path)

    with patch("app.core.tier_guard.enforce", side_effect=spy):
        await client.get("/health")
        resp = await client.get("/api/v1/projects/", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert calls == ["/health", "/api/v1/projects/"]


# ---------------------------------------------------------------------------
# Celery routes and beat
# ---------------------------------------------------------------------------


def test_task_routes_exist_for_the_sprint_tasks():
    from app.tasks.config import TASK_ROUTES

    for name in (
        "webhooks.deliver",
        "publishing.finalize_export",
        "analytics.import_royalties",
        "privacy.export",
        "privacy.erase",
        "proof_orders.poll",
    ):
        assert name in TASK_ROUTES, name


def test_missing_task_modules_are_not_included_or_scheduled(monkeypatch):
    from app.tasks import config

    monkeypatch.setattr(config, "_module_exists", lambda name: False)
    assert config.available_platform_task_modules() == []
    assert config.platform_beat_schedule() == {}

    monkeypatch.setattr(config, "_module_exists", lambda name: name == "app.tasks.webhooks")
    assert config.available_platform_task_modules() == ["app.tasks.webhooks"]
    assert set(config.platform_beat_schedule()) == {"webhooks-deliver-sweep"}


def test_worker_app_imports_with_the_sprint_modules_absent():
    from app.tasks import celery_app

    assert (
        "webhooks-deliver-sweep" not in celery_app.conf.beat_schedule
        or pathlib.Path(BACKEND / "app" / "tasks" / "webhooks.py").exists()
    )


def test_celery_tasks_declare_their_tenant_scope(celery_eager, caplog):
    """P-23 replaced the blanket per-task bypass (P-00) with declared scopes.

    An unscoped task gets no bypass (a tenant query in it fails closed); a
    SweepTask runs inside a named bypass carrying its reason; an
    OrgScopedTask runs inside tenant_context(org_id).
    """
    import logging
    import uuid

    from app.core.tenant import get_bypass_reason, get_current_org
    from app.tasks import celery_app
    from app.tasks.base import OrgScopedTask, SweepTask

    seen: dict = {}

    @celery_app.task(name="p00.test_probe")
    def probe():
        seen["plain"] = get_bypass_reason()

    @celery_app.task(name="p00.test_sweep_probe", base=SweepTask, sweep_reason="probe every org")
    def sweep_probe():
        seen["sweep"] = get_bypass_reason()

    @celery_app.task(name="p00.test_org_probe", base=OrgScopedTask)
    def org_probe(org_id):
        seen["org"] = (get_current_org(), get_bypass_reason())

    caplog.set_level(logging.INFO, logger="app.core.tenant")
    org = uuid.uuid4()
    probe.delay()
    sweep_probe.delay()
    org_probe.delay(str(org))
    assert seen["plain"] is None
    assert seen["sweep"] == "celery sweep p00.test_sweep_probe: probe every org"
    assert seen["org"] == (org, None)
    assert get_bypass_reason() is None  # reset after the task


# ---------------------------------------------------------------------------
# Rate limit: the public widget rule
# ---------------------------------------------------------------------------


def test_public_widget_rule_uses_the_setting_without_tier_scaling():
    from app.core.rate_limit import RuleSet
    from app.schemas.common import PlanTier

    rules = RuleSet()
    bucket, limit, window = rules.resolve("GET", "/api/v1/public/reviews/widget/abc", PlanTier.ENTERPRISE)
    assert bucket == "GET /api/v1/public/reviews/*"
    assert (limit, window) == (60, 60)


async def test_public_widget_is_keyed_by_ip_even_with_a_token(org_a):
    from fastapi import FastAPI

    from app.core.rate_limit import RateLimitMiddleware

    keys = []

    class Recorder:
        async def check_request(self, *a, **k):  # pragma: no cover - not used
            raise AssertionError

        async def check(self, key, limit, window):
            keys.append(key)

            class R:
                allowed = True
                remaining = 1
                reset_at = 0
                retry_after = None

            R.limit = limit
            return R

    inner = FastAPI()

    @inner.get("/api/v1/public/reviews/x")
    async def widget():
        return {}

    @inner.get("/api/v1/projects")
    async def projects():
        return {}

    app = RateLimitMiddleware(inner, limiter=Recorder(), enabled=True, trusted_proxy_hops=0)
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
        await c.get("/api/v1/public/reviews/x", headers=org_a.headers)
        await c.get("/api/v1/projects", headers=org_a.headers)
    assert keys[0].startswith("ip:")
    assert keys[1].startswith("user:")


# ---------------------------------------------------------------------------
# Model barrel and migrations
# ---------------------------------------------------------------------------


SPRINT_MODULES = (
    "webhooks",
    "reviews_public",
    "pen_names",
    "team",
    "royalties",
    "tax",
    "proof_orders",
    "forecast",
    "series_analytics",
    "bulk_ops",
    "privacy",
    "preferences",
)


def test_every_sprint_module_has_a_models_file_imported_by_the_barrel():
    barrel = (BACKEND / "app" / "models" / "__init__.py").read_text(encoding="utf-8")
    for module in SPRINT_MODULES:
        assert (BACKEND / "app" / "modules" / module / "models.py").exists(), module
        assert f"from app.modules.{module} import models" in barrel, module


def _revisions() -> dict[str, str | None]:
    out: dict[str, str | None] = {}
    for path in (BACKEND / "migrations" / "versions").glob("*.py"):
        tree = ast.parse(path.read_text(encoding="utf-8"))
        values = {}
        for node in tree.body:
            target = node.targets[0] if isinstance(node, ast.Assign) else getattr(node, "target", None)
            if isinstance(target, ast.Name) and target.id in ("revision", "down_revision") and node.value is not None:
                values[target.id] = ast.literal_eval(node.value)
        out[values["revision"]] = values.get("down_revision")
    return out


def test_migration_chain_is_linear_through_slot_20():
    revs = _revisions()
    children: dict[str | None, list[str]] = {}
    for rev, down in revs.items():
        children.setdefault(down, []).append(rev)
    assert all(len(v) == 1 for v in children.values()), "branched migration chain"
    heads = set(revs) - {d for d in revs.values() if d}
    assert heads == {"046_slot_20"}
    for n in range(33, 47):
        slot = f"0{n}_slot_{n - 26:02d}"
        assert slot in revs, slot
