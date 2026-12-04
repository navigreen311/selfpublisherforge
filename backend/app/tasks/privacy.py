"""Celery tasks for personal data export and erasure (P-12).

The task names are the contract pre-registered in ``app/tasks/config.py``:

* ``privacy.export(request_id)`` -- build the bundle for one export request.
* ``privacy.erase(request_id)`` -- erase the user named on one erasure request,
  if its grace period has ended. Queued with ``eta`` = the end of the grace
  period. Called with **no arguments** it sweeps every due erasure, so a beat
  entry (or an operator) can catch requests whose delayed message was lost.

Both run inside the worker's logged tenant bypass (``app/tasks/__init__.py``);
the service narrows itself to the request's org with ``tenant_context``. Both
are idempotent: they act only on requests still pending/scheduled.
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


async def export_async(request_id: str, session_factory: SessionFactory | None = None) -> dict[str, Any]:
    from app.modules.privacy.service import run_export

    async with (session_factory or async_session)() as db:
        outcome = await run_export(db, uuid.UUID(request_id))
        await db.commit()
    if session_factory is None:
        await _dispose_engine()
    return {"request_id": request_id, "status": outcome}


async def erase_async(request_id: str | None, session_factory: SessionFactory | None = None) -> dict[str, Any]:
    from app.core.tenant import tenant_bypass
    from app.modules.privacy.service import due_erasure_ids, execute_erasure

    results: dict[str, str] = {}
    async with (session_factory or async_session)() as db:
        if request_id is None:
            with tenant_bypass("privacy erase sweep: due requests across orgs"):
                ids = await due_erasure_ids(db)
        else:
            ids = [uuid.UUID(request_id)]
        for rid in ids:
            results[str(rid)] = await execute_erasure(db, rid)
            await db.commit()
    if session_factory is None:
        await _dispose_engine()
    return {"results": results}


@celery_app.task(
    name="privacy.export",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    soft_time_limit=300,
    time_limit=600,
)
def export_user_data(self: Any, request_id: str) -> dict[str, Any]:
    try:
        return dict(_run_async(export_async(request_id)))
    except SoftTimeLimitExceeded:
        logger.warning("privacy.export %s hit its soft time limit", request_id)
        raise
    except Exception as exc:  # transient DB errors: retry; run_export is idempotent
        logger.warning("privacy.export %s failed, retrying", request_id, exc_info=True)
        raise self.retry(exc=exc) from exc


@celery_app.task(
    name="privacy.erase",
    bind=True,
    max_retries=5,
    default_retry_delay=300,
    acks_late=True,
    soft_time_limit=300,
    time_limit=600,
)
def erase_user(self: Any, request_id: str | None = None) -> dict[str, Any]:
    try:
        result = dict(_run_async(erase_async(request_id)))
    except SoftTimeLimitExceeded:
        logger.warning("privacy.erase %s hit its soft time limit", request_id)
        raise
    except Exception as exc:
        logger.warning("privacy.erase %s failed, retrying", request_id, exc_info=True)
        raise self.retry(exc=exc) from exc

    # Delivered early (e.g. a broker redelivery): queue it again for its time.
    if request_id is not None and result["results"].get(request_id) == "not_due" and not self.request.is_eager:
        _requeue_for_schedule(request_id)
    return result


def _requeue_for_schedule(request_id: str) -> None:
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
        erase_user.apply_async(args=[request_id], eta=eta)


__all__ = ["erase_async", "erase_user", "export_async", "export_user_data"]
