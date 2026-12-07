"""Celery task that delivers notifications held back by quiet hours.

``notifications.deliver_deferred`` is queued by
``service.create_notification`` with ``eta`` = the end of the user's quiet
hours. It is org-scoped (P-23): the org is the snapshot's ``org_id``, the body
runs inside ``tenant_context`` for it, and the inbox row is loaded by
``(id, org_id)``.

Registration: the worker registers a task when it imports the module that
defines it. This module is imported by ``app.modules.notifications.service``
(at import time, below in that module), which ``app.tasks.advertising`` imports
at module level, so the worker knows the task. An explicit entry in the
worker's ``include`` list is requested in PARALLEL_BUILD_ESCALATION.md.
"""

from __future__ import annotations

import asyncio
import logging
from typing import Any

from app.tasks import celery_app
from app.tasks.base import OrgScopedTask

logger = logging.getLogger(__name__)


@celery_app.task(
    name="notifications.deliver_deferred",
    base=OrgScopedTask,
    org_id_arg="notification.org_id",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    acks_late=True,
    soft_time_limit=60,
    time_limit=120,
)
def deliver_deferred_task(
    self: Any,
    notification: dict[str, Any],
    push: bool = True,
    recipient_email: str | None = None,
    email_context: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Deliver the live push and/or email of a deferred notification."""
    from app.database import async_session
    from app.modules.notifications.service import deliver_deferred

    async def _run() -> str:
        async with async_session() as session:
            outcome = await deliver_deferred(
                session,
                notification,
                push=push,
                recipient_email=recipient_email,
                email_context=email_context,
            )
            await session.commit()
            return outcome

    loop = asyncio.new_event_loop()
    try:
        outcome = loop.run_until_complete(_run())
    except Exception as exc:
        logger.warning("Deferred delivery of notification %s failed: %s", notification.get("id"), exc)
        raise self.retry(exc=exc) from exc
    finally:
        loop.close()
    logger.info("Deferred notification %s: %s", notification.get("id"), outcome)
    return {"notification_id": notification.get("id"), "outcome": outcome}
