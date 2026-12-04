"""Celery task ``proof_orders.poll`` (P-11): poll the print vendor for status changes.

The name is the contract pre-registered in ``app/tasks/config.py`` (route and
a beat entry every 15 minutes). With no argument it sweeps every open order
across orgs -- the worker runs it inside the tenant bypass that
``app/tasks/__init__.py`` enters for every task -- and each write names the
order's own org. With ``order_id`` it polls that one order.

When no print vendor is configured the sweep does nothing and says why.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from typing import Any

from app.database import async_session
from app.modules.proof_orders.service import poll_orders
from app.tasks import celery_app

logger = logging.getLogger(__name__)


async def _poll_async(order_id: str | None) -> dict[str, Any]:
    async with async_session() as db:
        try:
            result = await poll_orders(db, order_id=uuid.UUID(order_id) if order_id else None)
            await db.commit()
        except Exception:
            await db.rollback()
            raise
    return result


def _run_async(coro: Any) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


@celery_app.task(name="proof_orders.poll", bind=True, max_retries=3, soft_time_limit=300, time_limit=600)
def poll_proof_orders(self: Any, order_id: str | None = None) -> dict[str, Any]:
    result: dict[str, Any] = _run_async(_poll_async(order_id))
    logger.info("proof_orders.poll: %s", result)
    return result
