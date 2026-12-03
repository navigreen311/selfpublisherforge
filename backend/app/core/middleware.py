"""
API Gateway middleware stack.

Provides:
- RequestTimingMiddleware  -- X-Response-Time header
- CorrelationIDMiddleware  -- X-Request-ID generation / propagation
- RequestLoggingMiddleware -- structured request/response logging
- SecurityHeadersMiddleware -- HSTS, CSP, X-Frame-Options, X-Content-Type-Options
"""

from __future__ import annotations

import logging
import re
import time
import uuid
from typing import Any

from fastapi import Request, Response
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint

from app.core.logging import correlation_id_ctx

logger = logging.getLogger("spf.middleware")

_SAFE_REQUEST_ID = re.compile(r"[A-Za-z0-9._:-]{1,128}")


# ---------------------------------------------------------------------------
# Correlation ID
# ---------------------------------------------------------------------------


class CorrelationIDMiddleware(BaseHTTPMiddleware):
    """
    Generate or propagate an ``X-Request-ID`` header.

    If the incoming request already carries the header, its value is reused;
    otherwise a new UUID-4 is created.  The value is stored on
    ``request.state.correlation_id`` so downstream code can access it.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        incoming = request.headers.get("X-Request-ID")
        # The header is client-controlled and lands in every log line: only
        # reuse a short token-like value, never arbitrary text.
        correlation_id = incoming if incoming and _SAFE_REQUEST_ID.fullmatch(incoming) else str(uuid.uuid4())
        request.state.correlation_id = correlation_id
        token = correlation_id_ctx.set(correlation_id)
        try:
            response = await call_next(request)
        finally:
            correlation_id_ctx.reset(token)
        response.headers["X-Request-ID"] = correlation_id
        return response


# ---------------------------------------------------------------------------
# Request Timing
# ---------------------------------------------------------------------------


class RequestTimingMiddleware(BaseHTTPMiddleware):
    """Add an ``X-Response-Time`` header (in milliseconds)."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        elapsed_ms = (time.perf_counter() - start) * 1000
        response.headers["X-Response-Time"] = f"{elapsed_ms:.2f}ms"
        return response


# ---------------------------------------------------------------------------
# Request Logging
# ---------------------------------------------------------------------------


class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """
    Log every request with method, path, status, duration and optional
    user context.
    """

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        start = time.perf_counter()
        response = await call_next(request)
        duration_ms = (time.perf_counter() - start) * 1000

        correlation_id: str = getattr(request.state, "correlation_id", "-")
        user: dict[str, Any] | None = getattr(request.state, "user", None)
        user_id = str(user["user_id"]) if user and "user_id" in user else "anonymous"

        logger.info(
            "request_completed",
            extra={
                "method": request.method,
                "path": request.url.path,
                "status_code": response.status_code,
                "duration_ms": round(duration_ms, 2),
                "correlation_id": correlation_id,
                "user_id": user_id,
                "client_ip": request.client.host if request.client else "unknown",
            },
        )
        return response


# ---------------------------------------------------------------------------
# Security Headers
# ---------------------------------------------------------------------------

# Default values -- production-ready but overridable.
#
# No X-XSS-Protection: browsers have removed the XSS auditor it controlled,
# and "1; mode=block" could itself be abused to blank pages. CSP replaces it.
# No HSTS "preload": that is a commitment to the browsers' preload list for
# every subdomain, made by submitting the domain, not by a header default.
_HSTS_HEADER = "Strict-Transport-Security"
API_CONTENT_SECURITY_POLICY = "default-src 'self'; frame-ancestors 'none'"

# Swagger UI and ReDoc load their JS/CSS from jsDelivr, run an inline
# bootstrap script and (ReDoc) a blob: worker. The API policy above blocks all
# of that and the docs page renders blank, so the docs routes get this one.
DOCS_CONTENT_SECURITY_POLICY = (
    "default-src 'self'; "
    "script-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net; "
    "style-src 'self' 'unsafe-inline' https://cdn.jsdelivr.net https://fonts.googleapis.com; "
    "font-src 'self' https://fonts.gstatic.com; "
    "img-src 'self' data: https://fastapi.tiangolo.com https://cdn.redoc.ly; "
    "worker-src 'self' blob:; "
    "frame-ancestors 'none'"
)

_DEFAULT_SECURITY_HEADERS: dict[str, str] = {
    _HSTS_HEADER: "max-age=63072000; includeSubDomains",
    "Content-Security-Policy": API_CONTENT_SECURITY_POLICY,
    "X-Frame-Options": "DENY",
    "X-Content-Type-Options": "nosniff",
    "Referrer-Policy": "strict-origin-when-cross-origin",
    "Permissions-Policy": "camera=(), microphone=(), geolocation=()",
}


def build_security_headers(*, hsts: bool, hsts_max_age: int = 63072000) -> dict[str, str]:
    """Return the header set for one deployment.

    HSTS is only sent when *hsts* is true: on a development machine a browser
    that has seen it refuses plain http to localhost for the whole max-age.
    """
    headers = dict(_DEFAULT_SECURITY_HEADERS)
    if hsts:
        headers[_HSTS_HEADER] = f"max-age={hsts_max_age}; includeSubDomains"
    else:
        headers.pop(_HSTS_HEADER)
    return headers


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """
    Inject security headers into every response.

    Custom headers can be passed at init time; defaults cover HSTS, CSP,
    X-Frame-Options, X-Content-Type-Options, Referrer-Policy and
    Permissions-Policy. Paths in *docs_paths* get
    ``DOCS_CONTENT_SECURITY_POLICY`` instead of the API policy so the
    interactive docs still render.
    """

    def __init__(
        self,
        app: Any,
        headers: dict[str, str] | None = None,
        docs_paths: tuple[str, ...] = (),
    ) -> None:
        super().__init__(app)
        self.headers = headers or _DEFAULT_SECURITY_HEADERS
        self.docs_paths = docs_paths

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        for name, value in self.headers.items():
            response.headers[name] = value
        if self.docs_paths and request.url.path in self.docs_paths and "Content-Security-Policy" in self.headers:
            response.headers["Content-Security-Policy"] = DOCS_CONTENT_SECURITY_POLICY
        return response
