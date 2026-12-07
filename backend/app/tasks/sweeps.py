"""Per-org fan-out sweeps for beat (P-23).

Beat sends a task with no arguments, so it cannot call an ``OrgScopedTask``
(which refuses to run without ``org_id``). Each sweep here finds the orgs (or
org + row pairs) that have work, inside a named ``tenant_bypass`` (it is a
``SweepTask``), and enqueues the org-scoped task once per pair with that
org's id. The org-scoped task then runs inside ``tenant_context(org_id)``.

The sweeps only read ids; they write nothing.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Awaitable, Callable
from datetime import UTC, datetime
from typing import Any

from app.tasks import celery_app
from app.tasks.base import SweepTask

logger = logging.getLogger(__name__)

_FANOUT_LIMIT = 5000


def _session_factory() -> Any:
    from app.database import async_session

    return async_session


def _run_async(coro: Awaitable[Any]) -> Any:
    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(coro)
    finally:
        loop.close()


async def _rows(query_builder: Callable[[], Any]) -> list[tuple[Any, ...]]:
    async with _session_factory()() as db:
        result = await db.execute(query_builder().limit(_FANOUT_LIMIT))
        return [tuple(row) for row in result.all()]


def _fan_out(task_name: str, kwargs_list: list[dict[str, Any]]) -> dict[str, Any]:
    task = celery_app.tasks[task_name]
    for kwargs in kwargs_list:
        task.apply_async(kwargs=kwargs)
    if len(kwargs_list) >= _FANOUT_LIMIT:
        logger.warning("sweep %s hit the fan-out limit (%d); the rest wait for the next run", task_name, _FANOUT_LIMIT)
    return {"task": task_name, "enqueued": len(kwargs_list)}


# ---------------------------------------------------------------------------
# Marketing
# ---------------------------------------------------------------------------


def _due_sequences_query() -> Any:
    from sqlalchemy import select

    from app.models.marketing import EmailSendStatus, EmailSequence, EmailTemplate

    return (
        select(EmailSequence.id, EmailSequence.org_id)
        .join(EmailTemplate, EmailTemplate.sequence_id == EmailSequence.id)
        .where(
            EmailTemplate.send_status == EmailSendStatus.SCHEDULED,
            EmailTemplate.scheduled_at <= datetime.now(UTC),
            EmailSequence.deleted_at.is_(None),
        )
        .distinct()
    )


@celery_app.task(
    name="sweeps.marketing_scheduled_emails",
    base=SweepTask,
    bind=True,
    sweep_reason="find email sequences with due emails across orgs, enqueue one task per sequence",
    max_retries=2,
    soft_time_limit=120,
    time_limit=240,
)
def marketing_scheduled_emails(self: Any) -> dict[str, Any]:
    rows = _run_async(_rows(_due_sequences_query))
    return _fan_out(
        "marketing.send_scheduled_emails",
        [{"sequence_id": str(seq_id), "org_id": str(org_id)} for seq_id, org_id in rows],
    )


def _orgs_with_scheduled_posts() -> Any:
    from sqlalchemy import select

    from app.models.marketing import SocialPost, SocialPostStatus

    return (
        select(SocialPost.org_id)
        .where(SocialPost.status == SocialPostStatus.SCHEDULED, SocialPost.deleted_at.is_(None))
        .distinct()
    )


@celery_app.task(
    name="sweeps.marketing_social_post_reminders",
    base=SweepTask,
    bind=True,
    sweep_reason="find orgs with scheduled social posts, enqueue one reminder task per org",
    max_retries=2,
    soft_time_limit=120,
    time_limit=240,
)
def marketing_social_post_reminders(self: Any) -> dict[str, Any]:
    rows = _run_async(_rows(_orgs_with_scheduled_posts))
    return _fan_out("marketing.send_social_post_reminders", [{"org_id": str(org_id)} for (org_id,) in rows])


def _orgs_with_active_arc_campaigns() -> Any:
    from sqlalchemy import select

    from app.models.marketing import ARCCampaign, ARCCampaignStatus

    return (
        select(ARCCampaign.org_id)
        .where(
            ARCCampaign.status.in_([ARCCampaignStatus.ACTIVE, ARCCampaignStatus.SENDING]),
            ARCCampaign.deleted_at.is_(None),
        )
        .distinct()
    )


@celery_app.task(
    name="sweeps.marketing_arc_follow_ups",
    base=SweepTask,
    bind=True,
    sweep_reason="find orgs with active ARC campaigns, enqueue one follow-up task per org",
    max_retries=2,
    soft_time_limit=120,
    time_limit=240,
)
def marketing_arc_follow_ups(self: Any) -> dict[str, Any]:
    rows = _run_async(_rows(_orgs_with_active_arc_campaigns))
    return _fan_out("marketing.send_arc_follow_ups", [{"org_id": str(org_id)} for (org_id,) in rows])


# ---------------------------------------------------------------------------
# Review intelligence
# ---------------------------------------------------------------------------


def _orgs_with_unanalysed_reviews() -> Any:
    from sqlalchemy import select

    from app.modules.review_intelligence.models import BookReview

    return (
        select(BookReview.org_id)
        .where(BookReview.sentiment.is_(None), BookReview.body.isnot(None), BookReview.deleted_at.is_(None))
        .distinct()
    )


@celery_app.task(
    name="sweeps.review_analyze_pending",
    base=SweepTask,
    bind=True,
    sweep_reason="find orgs with unanalysed reviews, enqueue one analysis task per org",
    max_retries=2,
    soft_time_limit=120,
    time_limit=240,
)
def review_analyze_pending(self: Any) -> dict[str, Any]:
    rows = _run_async(_rows(_orgs_with_unanalysed_reviews))
    return _fan_out("review_intelligence.analyze_pending_reviews", [{"org_id": str(org_id)} for (org_id,) in rows])


def _reviewed_books() -> Any:
    from sqlalchemy import select

    from app.modules.review_intelligence.models import BookReview

    return select(BookReview.org_id, BookReview.book_id).where(BookReview.deleted_at.is_(None)).distinct()


@celery_app.task(
    name="sweeps.review_velocity_snapshots",
    base=SweepTask,
    bind=True,
    sweep_reason="find reviewed books across orgs, enqueue one velocity snapshot task per book",
    max_retries=2,
    soft_time_limit=120,
    time_limit=240,
)
def review_velocity_snapshots(self: Any) -> dict[str, Any]:
    rows = _run_async(_rows(_reviewed_books))
    return _fan_out(
        "review_intelligence.compute_velocity_snapshots",
        [{"org_id": str(org_id), "book_id": str(book_id)} for org_id, book_id in rows],
    )


__all__ = [
    "marketing_arc_follow_ups",
    "marketing_scheduled_emails",
    "marketing_social_post_reminders",
    "review_analyze_pending",
    "review_velocity_snapshots",
]
