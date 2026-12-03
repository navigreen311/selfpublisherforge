"""FX-03: the real app (``create_app``) mounts rate limiting and security headers.

Every test builds a fresh app with ``app.main.create_app()`` so it goes
through the same middleware order production does. Rate limiting is OFF under
ENVIRONMENT=test (conftest sets it), so tests that need it switch it on
explicitly via the settings object and give the limiter an in-memory Redis.
"""

from __future__ import annotations

import logging
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from redis.exceptions import ConnectionError as RedisConnectionError

import app.core.rate_limit as rate_limit_module
import app.main as main_module
from app.core.rate_limit import RateLimitMiddleware
from app.core.rate_limiter import SlidingWindowRateLimiter

ORIGIN = "http://localhost:3000"
OPENAPI = "/api/v1/openapi.json"
LOGIN = "/api/v1/auth/login"


# ---------------------------------------------------------------------------
# In-memory Redis: just the sorted-set calls the sliding window makes
# ---------------------------------------------------------------------------


class FakeRedis:
    def __init__(self) -> None:
        self.store: dict[str, dict[str, float]] = {}

    def pipeline(self) -> FakePipeline:
        return FakePipeline(self)

    async def zrem(self, key: str, member: str) -> int:
        return 1 if self.store.get(key, {}).pop(member, None) is not None else 0

    async def zrange(self, key: str, start: int, stop: int, withscores: bool = False) -> list[Any]:
        items = sorted(self.store.get(key, {}).items(), key=lambda kv: kv[1])[start : stop + 1]
        return items if withscores else [m for m, _ in items]

    async def close(self) -> None:
        return None


class FakePipeline:
    def __init__(self, r: FakeRedis) -> None:
        self.r = r
        self.ops: list[tuple[str, tuple[Any, ...]]] = []

    def zremrangebyscore(self, key: str, _lo: Any, hi: float) -> FakePipeline:
        self.ops.append(("zrem", (key, hi)))
        return self

    def zadd(self, key: str, mapping: dict[str, float]) -> FakePipeline:
        self.ops.append(("zadd", (key, mapping)))
        return self

    def zcard(self, key: str) -> FakePipeline:
        self.ops.append(("zcard", (key,)))
        return self

    def expire(self, key: str, _ttl: int) -> FakePipeline:
        self.ops.append(("expire", (key,)))
        return self

    async def execute(self) -> list[Any]:
        out: list[Any] = []
        for op, args in self.ops:
            bucket = self.r.store.setdefault(args[0], {})
            if op == "zrem":
                for m in [m for m, s in bucket.items() if s <= args[1]]:
                    del bucket[m]
                out.append(0)
            elif op == "zadd":
                bucket.update(args[1])
                out.append(1)
            elif op == "zcard":
                out.append(len(bucket))
            else:
                out.append(True)
        return out


class DownRedis(FakeRedis):
    """Every pipeline fails as if Redis were unreachable."""

    def pipeline(self) -> FakePipeline:
        raise RedisConnectionError("connection refused")


# ---------------------------------------------------------------------------
# Fixtures
# ---------------------------------------------------------------------------


def _build(monkeypatch: pytest.MonkeyPatch, *, redis: Any | None = None, **settings_overrides: Any):
    """create_app() with settings overrides and (optionally) a fake Redis."""
    for name, value in settings_overrides.items():
        monkeypatch.setattr(main_module.settings, name, value)
    if redis is not None:
        monkeypatch.setattr(
            rate_limit_module,
            "_build_default_limiter",
            lambda: SlidingWindowRateLimiter(redis_client=redis),
        )
    return main_module.create_app()


def _client(app: Any) -> AsyncClient:
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://testserver")


@pytest.fixture
def limited_app(monkeypatch: pytest.MonkeyPatch):
    """Rate limiting ON, tiny limits so the tests stay fast."""
    return _build(
        monkeypatch,
        redis=FakeRedis(),
        RATE_LIMIT_ENABLED=True,
        RATE_LIMIT_OVERRIDES={f"GET {OPENAPI}": "3/60"},
    )


SECURITY_HEADERS = (
    "Content-Security-Policy",
    "X-Frame-Options",
    "X-Content-Type-Options",
    "Referrer-Policy",
    "Permissions-Policy",
)


def _csp_directive(policy: str, name: str) -> list[str]:
    """Source list of one CSP directive ([] if the directive is absent)."""
    for directive in policy.split(";"):
        tokens = directive.split()
        if tokens and tokens[0] == name:
            return tokens[1:]
    return []


def _assert_security_headers(resp: Any) -> None:
    for name in SECURITY_HEADERS:
        assert name in resp.headers, f"{name} missing on {resp.status_code}"
    assert resp.headers["X-Frame-Options"] == "DENY"
    assert resp.headers["X-Content-Type-Options"] == "nosniff"
    assert "frame-ancestors 'none'" in resp.headers["Content-Security-Policy"]
    assert "X-XSS-Protection" not in resp.headers


# ---------------------------------------------------------------------------
# Security headers
# ---------------------------------------------------------------------------


class TestSecurityHeaders:
    async def test_on_normal_response(self, monkeypatch):
        async with _client(_build(monkeypatch)) as c:
            resp = await c.get("/api/v1/health")
        assert resp.status_code == 200
        _assert_security_headers(resp)

    async def test_on_404(self, monkeypatch):
        async with _client(_build(monkeypatch)) as c:
            resp = await c.get("/api/v1/no-such-route")
        assert resp.status_code == 404
        _assert_security_headers(resp)

    async def test_on_429(self, limited_app):
        async with _client(limited_app) as c:
            for _ in range(3):
                assert (await c.get(OPENAPI)).status_code == 200
            resp = await c.get(OPENAPI)
        assert resp.status_code == 429
        _assert_security_headers(resp)

    async def test_hsts_absent_in_development(self, monkeypatch):
        app = _build(monkeypatch, ENVIRONMENT="development", SECURITY_HSTS_ENABLED=None)
        async with _client(app) as c:
            resp = await c.get("/api/v1/health")
        assert "Strict-Transport-Security" not in resp.headers

    async def test_hsts_present_outside_development(self, monkeypatch):
        app = _build(monkeypatch, ENVIRONMENT="staging", SECURITY_HSTS_ENABLED=None)
        async with _client(app) as c:
            resp = await c.get("/api/v1/health")
        hsts = resp.headers["Strict-Transport-Security"]
        assert hsts.startswith("max-age=63072000")
        assert "preload" not in hsts

    async def test_docs_page_gets_a_csp_that_lets_swagger_load(self, monkeypatch):
        async with _client(_build(monkeypatch)) as c:
            docs = await c.get("/api/v1/docs")
            api = await c.get("/api/v1/health")
        assert docs.status_code == 200
        # Swagger UI's bundle comes from jsDelivr and boots with an inline script.
        docs_scripts = _csp_directive(docs.headers["Content-Security-Policy"], "script-src")
        assert docs_scripts == ["'self'", "'unsafe-inline'", "https://cdn.jsdelivr.net"]
        # ...but that relaxation is confined to the docs routes.
        assert _csp_directive(api.headers["Content-Security-Policy"], "script-src") == []
        assert _csp_directive(api.headers["Content-Security-Policy"], "default-src") == ["'self'"]


# ---------------------------------------------------------------------------
# Correlation id
# ---------------------------------------------------------------------------


class TestCorrelationId:
    async def test_echoed(self, monkeypatch):
        async with _client(_build(monkeypatch)) as c:
            resp = await c.get("/api/v1/health", headers={"X-Request-ID": "abc-123"})
        assert resp.headers["X-Request-ID"] == "abc-123"

    async def test_generated_when_absent_and_on_404(self, monkeypatch):
        async with _client(_build(monkeypatch)) as c:
            resp = await c.get("/api/v1/no-such-route")
        assert len(resp.headers["X-Request-ID"]) == 36

    async def test_unsafe_incoming_value_is_replaced(self, monkeypatch):
        async with _client(_build(monkeypatch)) as c:
            resp = await c.get("/api/v1/health", headers={"X-Request-ID": "x" * 500})
        assert resp.headers["X-Request-ID"] != "x" * 500
        assert len(resp.headers["X-Request-ID"]) == 36

    async def test_on_429(self, limited_app):
        async with _client(limited_app) as c:
            for _ in range(3):
                await c.get(OPENAPI)
            resp = await c.get(OPENAPI, headers={"X-Request-ID": "rl-1"})
        assert resp.status_code == 429
        assert resp.headers["X-Request-ID"] == "rl-1"


# ---------------------------------------------------------------------------
# Rate limiting
# ---------------------------------------------------------------------------


class TestRateLimiting:
    async def test_429_after_limit_with_retry_after(self, limited_app):
        async with _client(limited_app) as c:
            ok = [await c.get(OPENAPI) for _ in range(3)]
            denied = await c.get(OPENAPI)
        assert [r.status_code for r in ok] == [200, 200, 200]
        assert ok[0].headers["X-RateLimit-Limit"] == "3"
        assert ok[-1].headers["X-RateLimit-Remaining"] == "0"
        assert denied.status_code == 429
        assert denied.json()["error"]["code"] == "RATE_LIMIT_EXCEEDED"
        assert 1 <= int(denied.headers["Retry-After"]) <= 60

    async def test_auth_endpoint_is_stricter(self, monkeypatch):
        """Login allows 5 per 5 min per IP; general GETs allow 100 per minute."""
        app = _build(monkeypatch, redis=FakeRedis(), RATE_LIMIT_ENABLED=True, RATE_LIMIT_OVERRIDES={})
        async with _client(app) as c:
            logins = [await c.post(LOGIN, json={}) for _ in range(6)]
            general = [await c.get(OPENAPI) for _ in range(6)]
        assert [r.status_code for r in logins[:5]] == [422] * 5
        assert logins[5].status_code == 429
        assert logins[0].headers["X-RateLimit-Limit"] == "5"
        assert int(logins[5].headers["Retry-After"]) >= 1
        # Same client, same moment: the general bucket is untouched.
        assert all(r.status_code == 200 for r in general)
        assert general[0].headers["X-RateLimit-Limit"] == "100"

    async def test_ids_in_the_path_share_one_bucket(self, monkeypatch):
        """Walking /x/1, /x/2... must not get a fresh allowance per id."""
        app = _build(
            monkeypatch,
            redis=FakeRedis(),
            RATE_LIMIT_ENABLED=True,
            RATE_LIMIT_OVERRIDES={"GET /api/v1/*": "3/60"},
        )
        async with _client(app) as c:
            codes = [(await c.get(f"/api/v1/no-such/{i}")).status_code for i in range(4)]
        assert codes == [404, 404, 404, 429]

    async def test_fails_open_with_a_log_line_when_redis_is_down(self, monkeypatch, caplog):
        monkeypatch.setattr(rate_limit_module, "_last_fail_open_log", 0.0)
        app = _build(
            monkeypatch,
            redis=DownRedis(),
            RATE_LIMIT_ENABLED=True,
            RATE_LIMIT_OVERRIDES={f"GET {OPENAPI}": "1/60"},
        )
        with caplog.at_level(logging.WARNING, logger="app.core.rate_limit"):
            async with _client(app) as c:
                codes = [(await c.get(OPENAPI)).status_code for _ in range(5)]
        assert codes == [200] * 5
        warnings = [r for r in caplog.records if "failing open" in r.getMessage()]
        # One line, not one per request.
        assert len(warnings) == 1

    async def test_cors_preflight_still_answered(self, limited_app):
        async with _client(limited_app) as c:
            resp = await c.options(
                LOGIN,
                headers={
                    "Origin": ORIGIN,
                    "Access-Control-Request-Method": "POST",
                    "Access-Control-Request-Headers": "content-type,authorization",
                },
            )
        assert resp.status_code == 200
        assert resp.headers["access-control-allow-origin"] == ORIGIN
        assert "X-RateLimit-Limit" not in resp.headers  # preflights are not counted

    async def test_429_carries_cors_headers_so_the_browser_can_read_it(self, limited_app):
        async with _client(limited_app) as c:
            for _ in range(3):
                await c.get(OPENAPI, headers={"Origin": ORIGIN})
            resp = await c.get(OPENAPI, headers={"Origin": ORIGIN})
        assert resp.status_code == 429
        assert resp.headers["access-control-allow-origin"] == ORIGIN
        exposed = resp.headers["access-control-expose-headers"].lower()
        assert "retry-after" in exposed
        assert "x-request-id" in exposed

    async def test_health_is_never_limited(self, monkeypatch):
        app = _build(
            monkeypatch,
            redis=FakeRedis(),
            RATE_LIMIT_ENABLED=True,
            RATE_LIMIT_OVERRIDES={"GET /api/v1/*": "1/60"},
        )
        async with _client(app) as c:
            codes = [(await c.get("/api/v1/health")).status_code for _ in range(5)]
        assert codes == [200] * 5


# ---------------------------------------------------------------------------
# Test environment: the suite is never throttled
# ---------------------------------------------------------------------------


class TestTestEnvironmentIsUnthrottled:
    async def test_create_app_under_environment_test_does_not_limit(self, monkeypatch):
        app = _build(
            monkeypatch,
            redis=FakeRedis(),
            ENVIRONMENT="test",
            RATE_LIMIT_ENABLED=None,
            RATE_LIMIT_OVERRIDES={f"GET {OPENAPI}": "1/60"},
        )
        async with _client(app) as c:
            codes = [(await c.get(OPENAPI)).status_code for _ in range(5)]
        assert codes == [200] * 5

    def test_the_shared_app_the_suite_uses_has_the_limiter_mounted_but_off(self):
        mounted = [m for m in main_module.app.user_middleware if m.cls is RateLimitMiddleware]
        assert len(mounted) == 1
        assert mounted[0].kwargs["enabled"] is False
