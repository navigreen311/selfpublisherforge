"""Celery tasks for the Publishing Operations Center.

- ``publishing.finalize_export``: render an EPUB/PDF, store it, and record the
  outcome on its ``ExportJob`` (completed with a storage key and download
  route, or failed with the reason). The name is the contract pre-registered
  in ``app/tasks/config.py`` (routed to ``file_queue``).
- ``publishing.sync_listing``: record a listing sync attempt. No platform
  adapter exists, so the listing is marked ``sync_pending`` -- never ``live``.

The work itself lives in ``app.modules.publishing_ops.export_runner`` and
``...listing_sync`` so the in-request fallback (broker unreachable) finishes
jobs exactly the same way.

Time limit strategy
-------------------
Each task declares explicit ``soft_time_limit`` and ``time_limit`` values
(in seconds) based on expected workload:
  - Quick   (notifications, status updates):   soft=60,   hard=120
  - Medium  (API calls, data sync):            soft=300,  hard=600
  - Long    (bulk imports, report generation):  soft=1800, hard=3600
  - V. Long (full analytics aggregation):       soft=3300, hard=3600
Global defaults in config.py are 3300/3600 but per-task limits take precedence.
"""

from __future__ import annotations

import asyncio
import concurrent.futures
import contextvars
import logging
import uuid
from collections.abc import Coroutine
from datetime import UTC, datetime
from typing import Any, TypeVar

from celery.exceptions import SoftTimeLimitExceeded

from app.modules.publishing_ops.listing_sync import SUPPORTED_PLATFORM_APIS
from app.tasks import celery_app
from app.tasks.base import OrgScopedTask

logger = logging.getLogger(__name__)

T = TypeVar("T")

# Kept for the docs that name it: the set of platforms with a real adapter.
_SUPPORTED_PLATFORM_APIS = SUPPORTED_PLATFORM_APIS


def _session_factory() -> Any:
    """The session maker tasks use (tests point it at their own database)."""
    from app.database import async_session

    return async_session


def _run(coro: Coroutine[Any, Any, T]) -> T:
    """Run a coroutine to completion from a (sync) task body.

    In a worker there is no running loop. Under an eager Celery inside an
    async caller there is one, so the coroutine runs on a fresh loop in a
    helper thread -- with a copy of this context, so the tenant state the
    worker signals set up stays in force.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        return asyncio.run(coro)
    ctx = contextvars.copy_context()
    with concurrent.futures.ThreadPoolExecutor(max_workers=1) as pool:
        return pool.submit(ctx.run, asyncio.run, coro).result()


@celery_app.task(
    name="publishing.finalize_export",
    base=OrgScopedTask,
    # Storage outages ("bucket unreachable") are worth retrying.
    transient_errors=("app.modules.publishing_ops.storage.ExportStorageError",),
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    soft_time_limit=1800,
    time_limit=3600,
)
def task_finalize_export(self, export_id: str, org_id: str, payload: dict) -> dict:
    """Generate, store and record one export. Safe to redeliver (idempotent)."""
    from app.core.tenant import tenant_context
    from app.modules.publishing_ops.export_runner import (
        ExportJobNotFoundError,
        mark_export_failed,
        run_export_job,
    )
    from app.modules.publishing_ops.storage import ExportStorageError

    export_uuid = uuid.UUID(export_id)
    org_uuid = uuid.UUID(org_id)
    retries_left = self.request.retries < self.max_retries

    async def _finalize() -> dict:
        with tenant_context(org_uuid):
            async with _session_factory()() as db:
                try:
                    job = await run_export_job(
                        db,
                        export_id=export_uuid,
                        org_id=org_uuid,
                        payload=payload,
                        raise_storage_errors=retries_left,
                    )
                except ExportStorageError:
                    await db.commit()  # keep the "waiting to retry" note
                    raise
                await db.commit()
                return {
                    "export_id": export_id,
                    "status": job.status,
                    "storage_key": job.storage_key,
                    "file_size_bytes": job.file_size_bytes,
                    "error": job.error,
                }

    async def _fail(reason: str) -> None:
        with tenant_context(org_uuid):
            async with _session_factory()() as db:
                await mark_export_failed(db, export_id=export_uuid, org_id=org_uuid, reason=reason)
                await db.commit()

    try:
        return _run(_finalize())
    except ExportJobNotFoundError:
        logger.warning("Export job %s not found for org %s; nothing to do", export_id, org_id)
        return {"export_id": export_id, "status": "not_found"}
    except ExportStorageError as exc:
        raise self.retry(exc=exc) from exc
    except SoftTimeLimitExceeded:
        logger.warning("Export %s hit the soft time limit", export_id)
        _run(_fail("The export took too long and was stopped."))
        raise


@celery_app.task(
    name="publishing.sync_listing",
    base=OrgScopedTask,
    bind=True,
    max_retries=5,
    default_retry_delay=120,
    acks_late=True,
    soft_time_limit=300,
    time_limit=600,
)
def task_sync_listing(
    self,
    listing_id: str,
    platform: str,
    account_credentials: dict | None = None,
    org_id: str | None = None,
) -> dict:
    """Record a sync attempt for a listing: it is marked ``sync_pending``.

    ``org_id`` is required (OrgScopedTask); the listing is loaded through a
    publishing account of that org, so a listing id from another org is
    "not found".
    """
    from sqlalchemy import select

    from app.models.publishing import Listing, PublishingAccount
    from app.modules.publishing_ops.listing_sync import record_sync_attempt

    async def _sync() -> dict:
        async with _session_factory()() as db:
            row = (
                await db.execute(
                    select(Listing, PublishingAccount.org_id)
                    .join(PublishingAccount, Listing.publishing_account_id == PublishingAccount.id)
                    .where(
                        Listing.id == uuid.UUID(listing_id),
                        PublishingAccount.org_id == uuid.UUID(str(org_id)),
                        Listing.deleted_at.is_(None),
                    )
                )
            ).first()
            now = datetime.now(UTC)
            if row is None:
                logger.warning("Listing %s not found in database", listing_id)
                return {
                    "listing_id": listing_id,
                    "platform": platform,
                    "status": "not_found",
                    "synced_at": now.isoformat(),
                    "message": f"Listing {listing_id} not found",
                }
            listing, listing_org_id = row
            effective_platform = str((listing.listing_data or {}).get("platform", platform))
            sync_status, message = await record_sync_attempt(
                db, listing, platform=effective_platform, org_id=listing_org_id
            )
            await db.commit()
            return {
                "listing_id": listing_id,
                "platform": effective_platform,
                "status": sync_status,
                "synced_at": now.isoformat(),
                "message": message,
            }

    try:
        return _run(_sync())
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.error("Listing sync failed for listing_id=%s: %s", listing_id, exc, exc_info=True)
        raise self.retry(exc=exc) from exc
