"""Celery task ``webhooks.deliver`` (P-06): outbound webhook delivery.

The name is the contract pre-registered in ``app/tasks/config.py`` (route to
the default queue; beat runs it every 60 s with no arguments).

* ``webhooks.deliver()`` -- **sweep**: fan undispatched ``platform_events``
  out into per-endpoint deliveries, then enqueue one task per due delivery
  (first attempts, retries whose backoff has elapsed, and attempts whose
  worker died mid-flight once their claim lease expires).
* ``webhooks.deliver(delivery_id=...)`` -- make the next attempt of one
  delivery. On a retryable failure it re-enqueues itself with
  ``countdown=<backoff>``; the beat sweep is the safety net if that message
  is lost. A duplicate message is harmless: each attempt is claimed with a
  conditional UPDATE, so only one worker sends it.

Like every task, this runs inside a logged tenant bypass
(``app/tasks/__init__.py``); the service filters by org explicitly.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from app.database import async_session
from app.tasks import celery_app

logger = logging.getLogger(__name__)


def _run_async(coro: Any) -> Any:
    """Run a coroutine on a fresh event loop (Celery workers are synchronous)."""
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _sweep_async() -> tuple[int, list[uuid.UUID]]:
    from app.modules.webhooks.service import sweep

    async with async_session() as db:
        return await sweep(db)


async def _attempt_async(delivery_id: uuid.UUID) -> Any:
    from app.modules.webhooks.service import attempt_delivery

    async with async_session() as db:
        return await attempt_delivery(db, delivery_id)


@celery_app.task(
    name="webhooks.deliver",
    bind=True,
    acks_late=True,
    soft_time_limit=120,
    time_limit=180,
    ignore_result=True,
)
def deliver(self: Any, delivery_id: str | None = None) -> dict[str, Any]:
    if delivery_id is None:
        created, due = _run_async(_sweep_async())
        for due_id in due:
            deliver.apply_async(kwargs={"delivery_id": str(due_id)})
        if created or due:
            logger.info("webhooks sweep | deliveries_created=%s enqueued=%s", created, len(due))
        return {"mode": "sweep", "deliveries_created": created, "enqueued": len(due)}

    outcome = _run_async(_attempt_async(uuid.UUID(str(delivery_id))))
    if outcome.retry_in is not None:
        deliver.apply_async(kwargs={"delivery_id": str(delivery_id)}, countdown=outcome.retry_in)
    return {
        "mode": "deliver",
        "delivery_id": str(delivery_id),
        "attempted": outcome.attempted,
        "status": outcome.status,
        "status_code": outcome.status_code,
        "retry_in": outcome.retry_in,
    }


__all__ = ["deliver"]
