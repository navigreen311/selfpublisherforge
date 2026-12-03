"""FX-03 unit tests: rule resolution, caller keying, settings switches."""

from __future__ import annotations

from datetime import timedelta
from unittest.mock import MagicMock, patch

import pytest

from app.config import Settings
from app.core.middleware import (
    DOCS_CONTENT_SECURITY_POLICY,
    build_security_headers,
)
from app.core.rate_limit import (
    RateLimitMiddleware,
    RuleSet,
    _build_default_limiter,
    _extract_identifier,
    parse_rule,
)
from app.core.security import create_access_token, create_refresh_token
from app.schemas.common import PlanTier


def _request(auth: str | None = None, host: str = "9.9.9.9", xff: str | None = None) -> MagicMock:
    request = MagicMock()
    request.state.user = None
    headers: dict[str, str] = {}
    if auth is not None:
        headers["Authorization"] = auth
    if xff is not None:
        headers["X-Forwarded-For"] = xff
    request.headers = headers
    request.client.host = host
    return request


class TestRuleSet:
    def test_ids_in_path_resolve_to_one_bucket(self):
        rules = RuleSet()
        b1 = rules.resolve("GET", "/api/v1/books/1")
        b2 = rules.resolve("GET", "/api/v1/books/2")
        assert b1 == b2 == ("GET /api/v1/*", 100, 60)

    def test_auth_rules_are_stricter_than_general(self):
        rules = RuleSet()
        assert rules.resolve("POST", "/api/v1/auth/login") == ("POST /api/v1/auth/login", 5, 300)
        assert rules.resolve("POST", "/api/v1/auth/register") == ("POST /api/v1/auth/register", 3, 3600)
        assert rules.resolve("POST", "/api/v1/auth/reset-password")[1:] == (3, 3600)
        # Added by FX-03: these routes exist but had no rule of their own.
        assert rules.resolve("POST", "/api/v1/auth/forgot-password")[1:] == (3, 3600)
        assert rules.resolve("POST", "/api/v1/auth/mfa/verify")[1:] == (5, 300)
        assert rules.resolve("POST", "/api/v1/projects")[1] == 30

    def test_unmatched_path_gets_default_per_method_bucket(self):
        assert RuleSet().resolve("GET", "/elsewhere") == ("GET *", 60, 60)

    def test_tier_and_global_multiplier_scale_limits(self):
        assert RuleSet().resolve("GET", "/api/v1/x", PlanTier.PRO)[1] == 500
        assert RuleSet(multiplier=2.0).resolve("POST", "/api/v1/auth/login")[1] == 10

    def test_override_replaces_rule_and_is_not_scaled(self):
        rules = RuleSet(overrides={"POST /api/v1/auth/login": "2/30"}, multiplier=10.0)
        assert rules.resolve("POST", "/api/v1/auth/login", PlanTier.ENTERPRISE) == (
            "POST /api/v1/auth/login",
            2,
            30,
        )

    def test_override_can_add_a_new_rule(self):
        rules = RuleSet(overrides={"GET /api/v1/export/*": "5/60"})
        assert rules.resolve("GET", "/api/v1/export/abc") == ("GET /api/v1/export/*", 5, 60)

    @pytest.mark.parametrize("spec", ["5", "a/60", "0/60", "5/0", "-1/60", ""])
    def test_bad_limit_spec_is_rejected(self, spec):
        with pytest.raises(ValueError):
            parse_rule(spec)

    @pytest.mark.parametrize("pattern", ["/api/v1/x", "get /api/v1/x", "GET api/v1/x"])
    def test_bad_pattern_is_rejected(self, pattern):
        with pytest.raises(ValueError):
            RuleSet(overrides={pattern: "5/60"})

    def test_non_positive_multiplier_rejected(self):
        with pytest.raises(ValueError):
            RuleSet(multiplier=0)


class TestCallerKeying:
    def test_valid_access_token_keys_by_user(self):
        token = create_access_token({"sub": "user-1", "org_id": "org-1"})
        assert _extract_identifier(_request(f"Bearer {token}")) == "user:user-1"

    def test_refresh_token_does_not_count_as_identity(self):
        token = create_refresh_token({"sub": "user-1", "org_id": "org-1"})
        assert _extract_identifier(_request(f"Bearer {token}")) == "ip:9.9.9.9"

    def test_forged_or_expired_token_falls_back_to_ip(self):
        expired = create_access_token({"sub": "user-1"}, expires_delta=timedelta(seconds=-10))
        assert _extract_identifier(_request(f"Bearer {expired}")) == "ip:9.9.9.9"
        assert _extract_identifier(_request("Bearer not.a.jwt")) == "ip:9.9.9.9"
        assert _extract_identifier(_request("Basic dXNlcjpwYXNz")) == "ip:9.9.9.9"

    def test_forwarded_for_ignored_unless_proxies_trusted(self):
        req = _request(xff="6.6.6.6, 1.1.1.1")
        assert _extract_identifier(req, trusted_proxy_hops=0) == "ip:9.9.9.9"

    def test_spoofed_leftmost_entry_is_not_used(self):
        # Client sent "6.6.6.6"; the ALB appended the real peer 1.1.1.1.
        req = _request(xff="6.6.6.6, 1.1.1.1")
        assert _extract_identifier(req, trusted_proxy_hops=1) == "ip:1.1.1.1"
        assert _extract_identifier(req, trusted_proxy_hops=2) == "ip:6.6.6.6"
        # More hops configured than entries present: take the leftmost.
        assert _extract_identifier(_request(xff="1.1.1.1"), trusted_proxy_hops=3) == "ip:1.1.1.1"

    def test_forwarded_for_default_comes_from_settings(self):
        req = _request(xff="1.1.1.1")
        with patch("app.core.rate_limit.get_settings") as gs:
            gs.return_value.RATE_LIMIT_TRUSTED_PROXY_HOPS = 0
            assert _extract_identifier(req) == "ip:9.9.9.9"
            gs.return_value.RATE_LIMIT_TRUSTED_PROXY_HOPS = 1
            assert _extract_identifier(req) == "ip:1.1.1.1"


class TestDefaultLimiter:
    def test_redis_client_has_short_timeouts(self):
        with (
            patch("app.core.rate_limit.get_settings") as gs,
            patch("app.core.rate_limit.redis_asyncio.from_url") as from_url,
        ):
            gs.return_value.REDIS_URL = "redis://example:6379/0"
            gs.return_value.RATE_LIMIT_REDIS_TIMEOUT_SECONDS = 0.25
            _build_default_limiter()
        from_url.assert_called_once_with(
            "redis://example:6379/0",
            decode_responses=True,
            socket_connect_timeout=0.25,
            socket_timeout=0.25,
        )

    def test_disabled_middleware_builds_no_client(self):
        with patch("app.core.rate_limit._build_default_limiter") as build:
            mw = RateLimitMiddleware(app=MagicMock(), enabled=False)
        build.assert_not_called()
        assert mw.limiter is None


class TestSettingsSwitches:
    def test_rate_limit_off_only_under_test_by_default(self):
        assert Settings(ENVIRONMENT="test").rate_limit_enabled is False
        assert Settings(ENVIRONMENT="development").rate_limit_enabled is True
        assert Settings(ENVIRONMENT="staging").rate_limit_enabled is True

    def test_rate_limit_explicit_setting_wins(self):
        assert Settings(ENVIRONMENT="test", RATE_LIMIT_ENABLED=True).rate_limit_enabled is True
        assert Settings(ENVIRONMENT="staging", RATE_LIMIT_ENABLED=False).rate_limit_enabled is False

    def test_hsts_off_in_development_and_test(self):
        assert Settings(ENVIRONMENT="development").hsts_enabled is False
        assert Settings(ENVIRONMENT="test").hsts_enabled is False
        assert Settings(ENVIRONMENT="staging").hsts_enabled is True
        assert Settings(ENVIRONMENT="development", SECURITY_HSTS_ENABLED=True).hsts_enabled is True


class TestSecurityHeaderSet:
    def test_with_and_without_hsts(self):
        on = build_security_headers(hsts=True, hsts_max_age=600)
        off = build_security_headers(hsts=False)
        assert on["Strict-Transport-Security"] == "max-age=600; includeSubDomains"
        assert "Strict-Transport-Security" not in off
        for headers in (on, off):
            assert "X-XSS-Protection" not in headers
            assert headers["X-Frame-Options"] == "DENY"

    def test_docs_policy_still_forbids_framing(self):
        assert "frame-ancestors 'none'" in DOCS_CONTENT_SECURITY_POLICY
