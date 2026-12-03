"""
Enhanced health-check endpoints.

- ``GET /health``          -- basic liveness (for load balancers)
- ``GET /health/ready``    -- readiness (DB, Redis, Celery broker), each check
                              bounded by ``READINESS_CHECK_TIMEOUT_SECONDS``
- ``GET /health/detailed`` -- full diagnostics (admin only)

``app.main`` mounts ``health_ready`` at ``/health/ready`` and
``/api/v1/health/ready``; ``/health`` there stays the plain liveness probe.
Elasticsearch is reported by ``/health/detailed`` but is not a readiness
condition: only the knowledge-vault search needs it, and a missing search
cluster must not take every API task out of the load balancer.
"""

from __future__ import annotations

import asyncio
import logging
import time
from collections.abc import Awaitable
from typing import Any

import redis.asyncio as redis
from elasticsearch import AsyncElasticsearch
from fastapi import APIRouter, Depends, HTTPException, status
from redis.exceptions import ConnectionError as RedisConnectionError
from redis.exceptions import RedisError
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, SQLAlchemyError
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.dependencies import require_role
from app.database import get_db

logger = logging.getLogger(__name__)

router = APIRouter(tags=["health"])

_start_time = time.time()

# Each readiness check gets at most this long; a black-holed dependency must
# not hang the probe past the load balancer's own timeout.
READINESS_CHECK_TIMEOUT_SECONDS = 2.0


def _uptime_seconds() -> float:
    return round(time.time() - _start_time, 2)


async def _check_db(db: AsyncSession) -> dict[str, Any]:
    """Verify database connectivity."""
    try:
        await db.execute(text("SELECT 1"))
        return {"status": "healthy"}
    except (SQLAlchemyError, DBAPIError, ConnectionError, TimeoutError, OSError) as exc:
        logger.warning("Database health check failed", exc_info=True)
        return {"status": "unhealthy", "error": str(exc)}


async def _ping_redis_url(url: str) -> None:
    r = redis.from_url(
        url,
        decode_responses=True,
        socket_connect_timeout=READINESS_CHECK_TIMEOUT_SECONDS,
        socket_timeout=READINESS_CHECK_TIMEOUT_SECONDS,
    )
    try:
        await r.ping()
    finally:
        await r.close()


async def _check_redis() -> dict[str, Any]:
    """Verify Redis connectivity."""
    settings = get_settings()
    try:
        await _ping_redis_url(settings.REDIS_URL)
        return {"status": "healthy"}
    except (RedisConnectionError, RedisError, ConnectionError, TimeoutError, OSError) as exc:
        logger.warning("Redis health check failed", exc_info=True)
        return {"status": "unhealthy", "error": str(exc)}


async def _check_broker() -> dict[str, Any]:
    """Verify the Celery broker is reachable (a Redis URL in every deployment)."""
    settings = get_settings()
    url = settings.CELERY_BROKER_URL
    if not url.startswith(("redis://", "rediss://")):
        return {"status": "unknown", "detail": "non-Redis broker is not probed"}
    try:
        await _ping_redis_url(url)
        return {"status": "healthy"}
    except (RedisConnectionError, RedisError, ConnectionError, TimeoutError, OSError) as exc:
        logger.warning("Celery broker health check failed", exc_info=True)
        return {"status": "unhealthy", "error": str(exc)}


async def _bounded(check: Awaitable[dict[str, Any]], name: str) -> dict[str, Any]:
    """Run one check under the readiness timeout."""
    try:
        return await asyncio.wait_for(check, timeout=READINESS_CHECK_TIMEOUT_SECONDS)
    except TimeoutError:
        logger.warning("%s readiness check timed out", name)
        return {"status": "unhealthy", "error": f"timed out after {READINESS_CHECK_TIMEOUT_SECONDS}s"}


async def _check_elasticsearch() -> dict[str, Any]:
    """Verify Elasticsearch connectivity."""
    settings = get_settings()
    try:
        es = AsyncElasticsearch(settings.ELASTICSEARCH_URL)
        info = await es.info()
        await es.close()
        return {"status": "healthy", "version": str(info.get("version", {}).get("number", "unknown"))}
    except (ConnectionError, TimeoutError, OSError, ValueError) as exc:
        logger.warning("Elasticsearch health check failed", exc_info=True)
        return {"status": "unhealthy", "error": str(exc)}


# -----------------------------------------------------------------------
# Endpoints
# -----------------------------------------------------------------------


@router.get("/health")
async def health_basic() -> dict[str, str]:
    """
    Basic liveness probe.

    Returns 200 as long as the process is running.  Suitable for
    Kubernetes liveness probes and load-balancer health checks.
    """
    settings = get_settings()
    return {"status": "healthy", "version": settings.APP_VERSION}


@router.get("/health/ready")
async def health_ready(db: AsyncSession = Depends(get_db)) -> dict[str, Any]:
    """
    Readiness probe.

    Checks the database, Redis and the Celery broker concurrently, each
    bounded by ``READINESS_CHECK_TIMEOUT_SECONDS``. Returns 503 if any of
    them is unreachable (a non-Redis broker is reported as "unknown" and
    does not fail readiness).
    """
    db_status, redis_status, broker_status = await asyncio.gather(
        _bounded(_check_db(db), "database"),
        _bounded(_check_redis(), "redis"),
        _bounded(_check_broker(), "broker"),
    )

    dependencies = {
        "database": db_status,
        "redis": redis_status,
        "broker": broker_status,
    }

    all_healthy = all(d["status"] in ("healthy", "unknown") for d in dependencies.values())

    result: dict[str, Any] = {
        "status": "ready" if all_healthy else "not_ready",
        "dependencies": dependencies,
    }

    if not all_healthy:
        raise HTTPException(
            status_code=status.HTTP_503_SERVICE_UNAVAILABLE,
            detail=result,
        )

    return result


@router.get("/health/detailed")
async def health_detailed(
    db: AsyncSession = Depends(get_db),
    _current_user: dict = Depends(require_role("admin", "owner")),
) -> dict[str, Any]:
    """
    Detailed health report.

    Includes version, uptime and full dependency status.
    **Requires admin or owner role.**
    """
    settings = get_settings()

    db_status = await _check_db(db)
    redis_status = await _check_redis()
    es_status = await _check_elasticsearch()

    dependencies = {
        "database": db_status,
        "redis": redis_status,
        "elasticsearch": es_status,
    }

    all_healthy = all(d["status"] == "healthy" for d in dependencies.values())

    return {
        "status": "healthy" if all_healthy else "degraded",
        "version": settings.APP_VERSION,
        "uptime_seconds": _uptime_seconds(),
        "environment": "development" if settings.DEBUG else "production",
        "dependencies": dependencies,
    }
