"""Celery tasks for the Production Pipeline module.

Handles deadline reminder notifications and overdue alerts.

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

import logging
from datetime import UTC, datetime

from celery.exceptions import SoftTimeLimitExceeded

from app.tasks import celery_app
from app.tasks.base import OrgScopedTask, SweepTask

logger = logging.getLogger(__name__)


@celery_app.task(
    name="production_pipeline.check_deadlines",
    base=SweepTask,
    sweep_reason="scan active pipelines across orgs for deadlines",
    bind=True,
    max_retries=3,
    default_retry_delay=60,
    soft_time_limit=300,
    time_limit=600,
)
def check_deadlines(self) -> dict:
    """Periodic task: scan active pipelines for upcoming and overdue deadlines.

    This task is meant to be scheduled via Celery Beat (e.g., every hour).
    It queries all active pipelines, identifies overdue and upcoming tasks,
    and dispatches notification events.
    """
    import asyncio

    loop = asyncio.new_event_loop()
    try:
        return loop.run_until_complete(_check_deadlines_async())
    except SoftTimeLimitExceeded:
        logger.warning("Task %s hit soft time limit, cleaning up", self.request.id)
        raise
    except Exception as exc:
        logger.error("check_deadlines failed: %s", exc, exc_info=True)
        raise self.retry(exc=exc) from exc
    finally:
        loop.close()


async def _check_deadlines_async() -> dict:
    """Async inner implementation for deadline checking."""
    from sqlalchemy import select

    from app.database import async_session
    from app.modules.production_pipeline.models import (
        Pipeline,
        PipelineStatus,
    )
    from app.modules.production_pipeline.workflow import (
        get_overdue_tasks,
        get_upcoming_deadlines,
    )

    now = datetime.now(UTC)
    overdue_count = 0
    reminder_count = 0

    async with async_session() as db:
        stmt = select(Pipeline).where(
            Pipeline.status == PipelineStatus.ACTIVE,
            Pipeline.deleted_at.is_(None),
        )
        result = await db.execute(stmt)
        pipelines = list(result.scalars().all())

        for pipeline in pipelines:
            tasks = pipeline.tasks or []

            # Overdue tasks
            overdue = get_overdue_tasks(tasks, now)
            for task in overdue:
                _send_overdue_alert(pipeline, task)
                overdue_count += 1

            # Tasks due within 48 hours
            upcoming = get_upcoming_deadlines(tasks, within_hours=48, now=now)
            for task in upcoming:
                _send_deadline_reminder(pipeline, task)
                reminder_count += 1

            # Pipeline-level deadline
            if pipeline.deadline and pipeline.deadline < now and pipeline.status == PipelineStatus.ACTIVE:
                _send_pipeline_overdue_alert(pipeline)

    logger.info(
        "Deadline check completed: %d overdue alerts, %d reminders sent",
        overdue_count,
        reminder_count,
    )
    return {
        "overdue_alerts": overdue_count,
        "reminders_sent": reminder_count,
        "pipelines_scanned": len(pipelines),
        "checked_at": now.isoformat(),
    }


@celery_app.task(
    name="production_pipeline.send_overdue_alert",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=30,
    soft_time_limit=60,
    time_limit=120,
)
def send_overdue_alert(self, pipeline_id: str, task_id: str, org_id: str | None = None) -> dict:
    """Notify the assignee of a pipeline task that it is overdue."""
    return _notify_assignee(pipeline_id, task_id, str(org_id), "overdue_alert")


@celery_app.task(
    name="production_pipeline.send_deadline_reminder",
    base=OrgScopedTask,
    bind=True,
    max_retries=3,
    default_retry_delay=30,
    soft_time_limit=60,
    time_limit=120,
)
def send_deadline_reminder(self, pipeline_id: str, task_id: str, org_id: str | None = None) -> dict:
    """Notify the assignee of a pipeline task that its deadline is near."""
    return _notify_assignee(pipeline_id, task_id, str(org_id), "deadline_reminder")


_ALERT_TEXT = {
    "overdue_alert": ("Task '{title}' is overdue", "A task in pipeline '{pipeline}' has passed its deadline."),
    "deadline_reminder": (
        "Task '{title}' deadline approaching",
        "A task in pipeline '{pipeline}' is approaching its deadline.",
    ),
}


def _notify_assignee(pipeline_id: str, task_id: str, org_id: str, alert_type: str) -> dict:
    """Load the task within ``org_id`` and notify its assignee.

    (P-23: this used to send the notification with ``user_id`` and ``org_id``
    both set to the pipeline id.) A task outside the org, or with no
    assignee, notifies nobody.
    """
    import asyncio
    from uuid import UUID

    from sqlalchemy import select

    from app.database import async_session
    from app.modules.production_pipeline.models import Pipeline, PipelineTask
    from app.tasks.notifications import create_in_app_notification_task

    async def _load() -> tuple[str, str, str | None] | None:
        async with async_session() as db:
            row = (
                await db.execute(
                    select(PipelineTask.title, Pipeline.name, PipelineTask.assignee_id)
                    .join(Pipeline, Pipeline.id == PipelineTask.pipeline_id)
                    .where(
                        PipelineTask.id == UUID(str(task_id)),
                        Pipeline.id == UUID(str(pipeline_id)),
                        Pipeline.org_id == UUID(org_id),
                    )
                )
            ).first()
            if row is None:
                return None
            return row[0], row[1], str(row[2]) if row[2] else None

    loop = asyncio.new_event_loop()
    try:
        loaded = loop.run_until_complete(_load())
    finally:
        loop.close()

    result = {
        "pipeline_id": pipeline_id,
        "task_id": task_id,
        "alert_type": alert_type.replace("_alert", ""),
        "sent_at": None,
    }
    if loaded is None:
        logger.warning("%s: task %s / pipeline %s not found in org %s", alert_type, task_id, pipeline_id, org_id)
        return {**result, "status": "not_found"}
    title, pipeline_name, assignee_id = loaded
    if assignee_id is None:
        return {**result, "status": "no_assignee"}

    subject, message = _ALERT_TEXT[alert_type]
    create_in_app_notification_task.delay(
        user_id=assignee_id,
        org_id=org_id,
        notification_type=alert_type,
        title=subject.format(title=title),
        message=message.format(pipeline=pipeline_name),
        data={"pipeline_id": pipeline_id, "task_id": task_id},
    )
    return {**result, "status": "sent", "sent_at": datetime.now(UTC).isoformat()}


# ── Internal helpers ──────────────────────────────────────────────────────


def _send_overdue_alert(pipeline, task) -> None:
    """Dispatch an async overdue alert notification."""
    send_overdue_alert.delay(str(pipeline.id), str(task.id), org_id=str(pipeline.org_id))


def _send_deadline_reminder(pipeline, task) -> None:
    """Dispatch an async deadline reminder notification."""
    send_deadline_reminder.delay(str(pipeline.id), str(task.id), org_id=str(pipeline.org_id))


def _send_pipeline_overdue_alert(pipeline) -> None:
    """Log a pipeline-level overdue alert."""
    logger.warning(
        "Pipeline '%s' (id=%s) is past its deadline of %s",
        pipeline.name,
        pipeline.id,
        pipeline.deadline,
    )
