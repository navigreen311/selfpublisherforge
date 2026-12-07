"""Celery tasks for personal data export and erasure (P-12).

The task names are the contract pre-registered in ``app/tasks/config.py``:

* ``privacy.export(request_id, org_id)`` -- build the bundle for one export
  request (``OrgScopedTask``: runs inside ``tenant_context(org_id)``).
* ``privacy.erase(request_id, org_id)`` -- erase the user named on one erasure
  request, if its grace period has ended. Queued with ``eta`` = the end of the
  grace period. Called with **no arguments** it sweeps every due erasure
  (``SweepTask``: a named tenant bypass), so the hourly beat entry catches
  requests whose delayed message was lost. A single request needs its org.
* ``privacy.expire_exports()`` -- hourly sweep: delete stored export bundles
  past their TTL and mark the requests expired.

The services resolve a request by id inside their own bypass, so before
calling them each per-request path checks that the request belongs to the
task's ``org_id`` (a forged pair finds nothing). All three are idempotent:
they act only on requests still pending/scheduled/ready.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Callable
from typing import Any

from celery.exceptions import SoftTimeLimitExceeded

from app.database import async_session
from app.tasks import celery_app
from app.tasks.base import OrgScopedTask, SweepTask

logger = logging.getLogger(__name__)

SessionFactory = Callable[[], Any]


def _run_async(coro: Any) -> Any:
    """Run an async coroutine from a synchronous Celery task."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _dispose_engine() -> None:
    # Each task runs on a fresh event loop; pooled connections are bound to
    # the loop that opened them, so do not hand them to the next task.
    from app.database import engine

    await engine.dispose()


async def _request_in_org(db: Any, request_id: uuid.UUID, org_id: str | None) -> bool:
    """True if the request exists in ``org_id`` (checked under that org's context)."""
    from sqlalchemy import select

    from app.core.tenant import tenant_context
    from app.modules.privacy.models import PrivacyRequest

    if not org_id:
        return False
    with tenant_context(org_id):
        found = (
            await db.execute(
                select(PrivacyRequest.id).where(
                    PrivacyRequest.id == request_id, PrivacyRequest.org_id == uuid.UUID(str(org_id))
                )
            )
        ).scalar_one_or_none()
    return found is not None


async def export_async(
    request_id: str, org_id: str | None = None, session_factory: SessionFactory | None = None
) -> dict[str, Any]:
    from app.modules.privacy.service import run_export

    async with (session_factory or async_session)() as db:
        if not await _request_in_org(db, uuid.UUID(request_id), org_id):
            outcome = "missing"
        else:
            outcome = await run_export(db, uuid.UUID(request_id))
            await db.commit()
    if session_factory is None:
        await _dispose_engine()
    return {"request_id": request_id, "status": outcome}


async def erase_async(
    request_id: str | None, org_id: str | None = None, session_factory: SessionFactory | None = None
) -> dict[str, Any]:
    from app.core.tenant import tenant_bypass
    from app.modules.privacy.service import due_erasure_ids, execute_erasure

    results: dict[str, str] = {}
    async with (session_factory or async_session)() as db:
        if request_id is None:
            with tenant_bypass("privacy erase sweep: due requests across orgs"):
                ids = await due_erasure_ids(db)
        elif await _request_in_org(db, uuid.UUID(request_id), org_id):
            ids = [uuid.UUID(request_id)]
        else:
            ids = []
            results[request_id] = "missing"
        for rid in ids:
            results[str(rid)] = await execute_erasure(db, rid)
            await db.commit()
    if session_factory is None:
        await _dispose_engine()
    return {"results": results}


@celery_app.task(
    name="privacy.export",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    soft_time_limit=300,
    time_limit=600,
)
def export_user_data(self: Any, request_id: str, org_id: str | None = None) -> dict[str, Any]:
    try:
        return dict(_run_async(export_async(request_id, org_id)))
    except SoftTimeLimitExceeded:
        logger.warning("privacy.export %s hit its soft time limit", request_id)
        raise
    except Exception as exc:  # transient DB errors: retry; run_export is idempotent
        logger.warning("privacy.export %s failed, retrying", request_id, exc_info=True)
        raise self.retry(exc=exc) from exc


@celery_app.task(
    name="privacy.erase",
    base=SweepTask,
    sweep_reason="erase every request whose grace period has ended",
    bind=True,
    max_retries=5,
    default_retry_delay=300,
    acks_late=True,
    soft_time_limit=300,
    time_limit=600,
)
def erase_user(self: Any, request_id: str | None = None, org_id: str | None = None) -> dict[str, Any]:
    if request_id is not None and not org_id:
        from app.tasks.reliability import MissingOrgIdError

        raise MissingOrgIdError("privacy.erase for one request requires its org_id; refused.")
    try:
        result = dict(_run_async(erase_async(request_id, org_id)))
    except SoftTimeLimitExceeded:
        logger.warning("privacy.erase %s hit its soft time limit", request_id)
        raise
    except Exception as exc:
        logger.warning("privacy.erase %s failed, retrying", request_id, exc_info=True)
        raise self.retry(exc=exc) from exc

    # Delivered early (e.g. a broker redelivery): queue it again for its time.
    if request_id is not None and result["results"].get(request_id) == "not_due" and not self.request.is_eager:
        _requeue_for_schedule(request_id, str(org_id))
    return result


def _requeue_for_schedule(request_id: str, org_id: str) -> None:
    async def _when() -> Any:
        from sqlalchemy import select

        from app.core.tenant import tenant_bypass
        from app.modules.privacy.models import PrivacyRequest

        async with async_session() as db:
            with tenant_bypass("privacy erase: read schedule"):
                when = (
                    await db.execute(
                        select(PrivacyRequest.scheduled_for).where(PrivacyRequest.id == uuid.UUID(request_id))
                    )
                ).scalar_one_or_none()
        await _dispose_engine()
        return when

    eta = _run_async(_when())
    if eta is not None:
        erase_user.apply_async(args=[request_id], kwargs={"org_id": org_id}, eta=eta)


async def expire_exports_async(session_factory: SessionFactory | None = None) -> dict[str, Any]:
    """Expire every ready export past its TTL (all orgs; the task bypasses)."""
    from datetime import UTC, datetime

    from sqlalchemy import select

    from app.modules.privacy.models import PrivacyRequest
    from app.modules.privacy.service import KIND_EXPORT, STATUS_READY, _expire_due_exports

    now = datetime.now(UTC)
    async with (session_factory or async_session)() as db:
        reqs = list(
            (
                await db.execute(
                    select(PrivacyRequest).where(
                        PrivacyRequest.kind == KIND_EXPORT,
                        PrivacyRequest.status == STATUS_READY,
                        PrivacyRequest.expires_at.is_not(None),
                        PrivacyRequest.expires_at <= now,
                    )
                )
            )
            .scalars()
            .all()
        )
        await _expire_due_exports(db, reqs, now)
        await db.commit()
    if session_factory is None:
        await _dispose_engine()
    return {"expired": len(reqs)}


@celery_app.task(
    name="privacy.expire_exports",
    base=SweepTask,
    sweep_reason="delete export bundles past their TTL across orgs",
    bind=True,
    max_retries=3,
    acks_late=True,
    soft_time_limit=300,
    time_limit=600,
)
def expire_exports(self: Any) -> dict[str, Any]:
    return dict(_run_async(expire_exports_async()))


__all__ = ["erase_async", "erase_user", "expire_exports", "expire_exports_async", "export_async", "export_user_data"]
