"""
Redis-based rate limiter with sliding window algorithm, and the middleware
that enforces it (mounted in app/main.py).

Supports tier-based limits, endpoint-specific rules
(app/core/rate_limits_config.py) and settings overrides
(RATE_LIMIT_* in app/config.py). Re-exports the new rate limiter
implementation for backward compatibility.
"""

from __future__ import annotations

import logging
import time
from typing import Any

import redis.asyncio as redis_asyncio
from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import JSONResponse

from app.config import get_settings
from app.core.rate_limiter import (
    SlidingWindowRateLimiter as _NewSlidingWindowRateLimiter,
)
from app.core.rate_limits_config import RATE_LIMITS, TIER_MULTIPLIERS, RateLimitRule, match_pattern
from app.core.security import decode_token
from app.schemas.common import PlanTier

logger = logging.getLogger(__name__)

# Re-export for backward compatibility
RateLimitTier = PlanTier

# Legacy constants for backward compatibility
DEFAULT_TIER_LIMITS: dict[PlanTier, int] = {
    PlanTier.FREE: 60,
    PlanTier.PRO: 300,
    PlanTier.ENTERPRISE: 1000,
}

ENDPOINT_OVERRIDES: dict[str, dict[PlanTier, int]] = {
    "/api/v1/ai/": {
        PlanTier.FREE: 10,
        PlanTier.PRO: 60,
        PlanTier.ENTERPRISE: 200,
    },
    "/api/v1/generation/": {
        PlanTier.FREE: 10,
        PlanTier.PRO: 60,
        PlanTier.ENTERPRISE: 200,
    },
}

WINDOW_SIZE = 60  # seconds (1 minute)


# ---------------------------------------------------------------------------
# Backward Compatibility Wrapper
# ---------------------------------------------------------------------------


class SlidingWindowRateLimiter:
    """
    Backward-compatible wrapper around the new rate limiter.

    This maintains the old API: check(identifier, tier, path) -> (bool, dict)
    while using the new implementation under the hood.
    """

    def __init__(self, redis_client: Any | None = None) -> None:
        self._limiter = _NewSlidingWindowRateLimiter(redis_client=redis_client)

    async def _get_redis(self) -> Any:
        """Get the Redis client (for test compatibility)."""
        return await self._limiter._get_redis()

    def _resolve_limit(self, tier: PlanTier, path: str) -> int:
        """Return the applicable rate limit for a tier + path combination."""
        for prefix, overrides in ENDPOINT_OVERRIDES.items():
            if path.startswith(prefix):
                return overrides.get(tier, DEFAULT_TIER_LIMITS[tier])
        return DEFAULT_TIER_LIMITS[tier]

    async def check(
        self,
        identifier: str,
        tier: PlanTier = PlanTier.FREE,
        path: str = "/",
    ) -> tuple[bool, dict[str, str]]:
        """
        Check whether the request is allowed (legacy API).

        Returns:
            (allowed, headers) where *headers* is a dict of
            X-RateLimit-* response headers.
        """
        limit = self._resolve_limit(tier, path)
        key = identifier

        result = await self._limiter.check(key, limit, WINDOW_SIZE)

        headers = {
            "X-RateLimit-Limit": str(result.limit),
            "X-RateLimit-Remaining": str(result.remaining),
            "X-RateLimit-Reset": str(result.reset_at),
        }

        return result.allowed, headers

    async def close(self) -> None:
        """Close the underlying Redis connection."""
        await self._limiter.close()

    @property
    def _redis(self) -> Any:
        """Access to internal Redis client (for test compatibility)."""
        return self._limiter._redis


# Module-level singleton -------------------------------------------------
_limiter: SlidingWindowRateLimiter | None = None


def get_rate_limiter() -> SlidingWindowRateLimiter:
    """Return (and lazily create) the module-level rate limiter."""
    global _limiter
    if _limiter is None:
        _limiter = SlidingWindowRateLimiter()
    return _limiter


def _extract_tier(request: Request) -> PlanTier:
    """
    Determine the caller's tier from the request state.

    Falls back to FREE if no tier information is available.
    """
    user: dict[str, Any] | None = getattr(request.state, "user", None)
    if user and "tier" in user:
        try:
            return PlanTier(user["tier"])
        except ValueError:
            pass
    return PlanTier.FREE


def _client_ip(request: Request, trusted_proxy_hops: int) -> str:
    """The caller's IP. X-Forwarded-For only counts behind trusted proxies.

    Each proxy appends the address it received the request from, so with N
    trusted proxies the client is the N-th entry from the RIGHT. The leftmost
    entry is whatever the client sent: trusting it lets any client pick its
    own bucket on every request, which switches the limiter off.
    """
    if trusted_proxy_hops > 0:
        forwarded = request.headers.get("X-Forwarded-For")
        if forwarded:
            hops = [part.strip() for part in forwarded.split(",") if part.strip()]
            if hops:
                return hops[-min(trusted_proxy_hops, len(hops))]
    return request.client.host if request.client else "unknown"


def _user_id_from_bearer(request: Request) -> str | None:
    """Return ``sub`` of a valid *access* token in the Authorization header.

    The middleware runs before any route dependency, so nothing has put the
    user on ``request.state`` yet; the token is the only place to learn who is
    calling. The signature and expiry are checked, so a forged or expired
    token falls back to IP keying rather than choosing its own bucket.
    """
    auth = request.headers.get("Authorization")
    if not auth or not auth.lower().startswith("bearer "):
        return None
    try:
        payload = decode_token(auth[7:].strip())
    except ValueError:
        return None
    if payload.get("type") != "access":
        return None
    sub = payload.get("sub")
    return str(sub) if sub else None


def _extract_identifier(request: Request, trusted_proxy_hops: int | None = None) -> str:
    """
    Build a unique identifier for rate limiting.

    Authenticated users are keyed by user id (from ``request.state.user`` if a
    caller set it, else from a valid bearer access token); anonymous callers
    by IP. Keyed per user, not per org, so one busy teammate cannot exhaust
    the whole organization's allowance.
    """
    user: dict[str, Any] | None = getattr(request.state, "user", None)
    if user and "user_id" in user:
        return f"user:{user['user_id']}"
    user_id = _user_id_from_bearer(request)
    if user_id:
        return f"user:{user_id}"
    if trusted_proxy_hops is None:
        trusted_proxy_hops = get_settings().RATE_LIMIT_TRUSTED_PROXY_HOPS
    return f"ip:{_client_ip(request, trusted_proxy_hops)}"


# ---------------------------------------------------------------------------
# Rule resolution
# ---------------------------------------------------------------------------

# Rules missing from rate_limits_config.RATE_LIMITS for auth routes that exist
# in modules/auth/router.py. forgot-password sends an email per call;
# mfa/verify checks a 6-digit code, so 10 per 5 minutes (the auth catch-all)
# is too loose for it.
_EXTRA_RULES: dict[str, RateLimitRule] = {
    "POST /api/v1/auth/forgot-password": RateLimitRule(limit=3, window=3600),
    "POST /api/v1/auth/mfa/verify": RateLimitRule(limit=5, window=300),
}

# Public review widget (P-07), mounted at /api/v1/public/reviews in main.py.
# Embedded on third-party sites and called anonymously, so it is keyed by
# client IP even if a bearer token happens to be present, and its limit comes
# from settings.PUBLIC_WIDGET_RATE_LIMIT exactly (no tier scaling: anonymous
# callers have no tier). RATE_LIMIT_OVERRIDES can still replace it.
PUBLIC_WIDGET_PREFIX = "/api/v1/public/reviews"
_IP_KEYED_PREFIXES: tuple[str, ...] = (PUBLIC_WIDGET_PREFIX,)


def _public_widget_patterns() -> list[str]:
    return [f"{method} {PUBLIC_WIDGET_PREFIX}{suffix}" for method in ("GET", "POST") for suffix in ("", "/*")]


# Paths never counted: load balancer / uptime probes and Prometheus scrapes.
_EXEMPT_PREFIXES: tuple[str, ...] = ("/health", "/api/v1/health", "/metrics")


def parse_rule(spec: str) -> RateLimitRule:
    """Parse ``"<limit>/<window seconds>"``, e.g. ``"5/300"``."""
    try:
        limit_s, window_s = spec.split("/", 1)
        rule = RateLimitRule(limit=int(limit_s), window=int(window_s))
    except ValueError as exc:
        raise ValueError(f"Invalid rate limit {spec!r}: expected '<limit>/<window seconds>'") from exc
    if rule.limit < 1 or rule.window < 1:
        raise ValueError(f"Invalid rate limit {spec!r}: limit and window must be positive")
    return rule


def _validate_pattern(pattern: str) -> None:
    method, sep, path = pattern.partition(" ")
    if not sep or not method.isupper() or not path.startswith("/"):
        raise ValueError(f"Invalid rate limit pattern {pattern!r}: expected 'METHOD /path'")


class RuleSet:
    """The effective rules: built-ins, extras, then settings overrides.

    ``resolve`` returns the *bucket* a request counts against: the matching
    rule's pattern. Counting per rule rather than per literal path matters:
    with the path in the key, ``GET /books/1``, ``GET /books/2``... each got a
    fresh allowance, so walking IDs was never limited.
    """

    def __init__(self, overrides: dict[str, str] | None = None, multiplier: float = 1.0) -> None:
        if multiplier <= 0:
            raise ValueError("RATE_LIMIT_MULTIPLIER must be positive")
        self.multiplier = multiplier
        self.rules: dict[str, RateLimitRule] = {**RATE_LIMITS, **_EXTRA_RULES}
        self.exact: set[str] = set()
        widget_rule = parse_rule(get_settings().PUBLIC_WIDGET_RATE_LIMIT)
        for pattern in _public_widget_patterns():
            self.rules[pattern] = widget_rule
            self.exact.add(pattern)
        for pattern, spec in (overrides or {}).items():
            _validate_pattern(pattern)
            self.rules[pattern] = parse_rule(spec)
            self.exact.add(pattern)

    def resolve(self, method: str, path: str, tier: PlanTier = PlanTier.FREE) -> tuple[str, int, int]:
        """Return ``(bucket, limit, window_seconds)`` for one request."""
        best: tuple[int, str, RateLimitRule] | None = None
        for pattern, rule in self.rules.items():
            pattern_method, pattern_path = pattern.split(" ", 1)
            if pattern_method != method or not match_pattern(pattern_path, path):
                continue
            # Same specificity score as rate_limits_config.find_rate_limit.
            specificity = len(pattern_path) - pattern_path.count("*") * 100
            if best is None or specificity > best[0]:
                best = (specificity, pattern, rule)
        if best is None:
            bucket, rule = f"{method} *", _DEFAULT_RULE
        else:
            _, bucket, rule = best
        if bucket in self.exact:
            return bucket, rule.limit, rule.window
        scale = TIER_MULTIPLIERS.get(tier, 1.0) * self.multiplier
        return bucket, max(1, int(rule.limit * scale)), rule.window


_DEFAULT_RULE = RateLimitRule(limit=60, window=60)  # find_rate_limit's default


def _build_default_limiter() -> _NewSlidingWindowRateLimiter:
    """The production limiter: Redis with short socket timeouts.

    Without timeouts a black-holed Redis would stall every request for the OS
    connect timeout before failing open.
    """
    settings = get_settings()
    timeout = settings.RATE_LIMIT_REDIS_TIMEOUT_SECONDS
    client = redis_asyncio.from_url(
        settings.REDIS_URL,
        decode_responses=True,
        socket_connect_timeout=timeout,
        socket_timeout=timeout,
    )
    return _NewSlidingWindowRateLimiter(redis_client=client)


# One warning per interval while the backend is down, not one per request.
_FAIL_OPEN_LOG_INTERVAL = 60.0
_last_fail_open_log = 0.0


def _log_fail_open() -> None:
    global _last_fail_open_log
    now = time.monotonic()
    if now - _last_fail_open_log >= _FAIL_OPEN_LOG_INTERVAL or _last_fail_open_log == 0.0:
        _last_fail_open_log = now
        logger.warning(
            "Rate limiter backend unavailable; failing open (requests are NOT being limited)",
            exc_info=True,
        )


class RateLimitMiddleware(BaseHTTPMiddleware):
    """
    Enforce per-caller, per-rule rate limits.

    Keyed by user id when a valid access token is present, else client IP.
    Over the limit -> 429 with ``Retry-After`` and ``X-RateLimit-*``. If the
    limiter backend fails for any reason the request is let through and a
    warning is logged (fail open: an outage of Redis must not become an outage
    of the API).

    ``enabled=False`` makes it a pass-through; main.py passes
    ``settings.rate_limit_enabled``, which is False under ENVIRONMENT=test.
    """

    def __init__(
        self,
        app: Any,
        limiter: SlidingWindowRateLimiter | None = None,
        *,
        enabled: bool = True,
        trusted_proxy_hops: int | None = None,
        rules: RuleSet | None = None,
    ) -> None:
        super().__init__(app)
        self.enabled = enabled
        self.trusted_proxy_hops = trusted_proxy_hops
        self.rules = rules or RuleSet()
        self._legacy_limiter: Any = None
        self.limiter: Any = None
        if limiter is None:
            self.limiter = _build_default_limiter() if enabled else None
        elif type(limiter) is SlidingWindowRateLimiter:
            # Plain legacy wrapper: use the implementation inside it.
            self.limiter = limiter._limiter
        elif hasattr(limiter, "check_request"):
            # New limiter instance (or a stand-in for one).
            self.limiter = limiter
        else:
            # Legacy check(identifier, tier, path) API, including subclasses
            # of the wrapper that override check().
            self._legacy_limiter = limiter

    async def _check(self, request: Request) -> tuple[bool, dict[str, str]]:
        if request.url.path.startswith(_IP_KEYED_PREFIXES):
            hops = self.trusted_proxy_hops
            if hops is None:
                hops = get_settings().RATE_LIMIT_TRUSTED_PROXY_HOPS
            identifier = f"ip:{_client_ip(request, hops)}"
        else:
            identifier = _extract_identifier(request, self.trusted_proxy_hops)
        tier = _extract_tier(request)
        path = request.url.path
        if self._legacy_limiter is not None:
            allowed, headers = await self._legacy_limiter.check(identifier=identifier, tier=tier, path=path)
            return allowed, dict(headers)

        bucket, limit, window = self.rules.resolve(request.method, path, tier)
        result = await self.limiter.check(f"{identifier}:{bucket}", limit, window)
        headers = {
            "X-RateLimit-Limit": str(result.limit),
            "X-RateLimit-Remaining": str(result.remaining),
            "X-RateLimit-Reset": str(result.reset_at),
        }
        if not result.allowed:
            headers["Retry-After"] = str(result.retry_after if result.retry_after is not None else window)
        return result.allowed, headers

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        if not self.enabled or request.method == "OPTIONS" or request.url.path.startswith(_EXEMPT_PREFIXES):
            return await call_next(request)

        try:
            allowed, headers = await self._check(request)
        except Exception:  # fail open on ANY limiter failure, by design
            _log_fail_open()
            return await call_next(request)

        if not allowed:
            headers.setdefault("Retry-After", "60")
            return JSONResponse(
                status_code=429,
                content={
                    "error": {
                        "code": "RATE_LIMIT_EXCEEDED",
                        "message": "Too many requests. Please try again later.",
                    }
                },
                headers=headers,
            )

        response = await call_next(request)
        for name, value in headers.items():
            response.headers[name] = value
        return response
