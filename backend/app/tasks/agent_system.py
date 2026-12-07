"""Celery tasks for async agent execution and workflow step execution.

These tasks run outside the HTTP request/response cycle, allowing
long-running LLM calls and multi-step workflows to proceed asynchronously.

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
import contextvars
import logging
import threading
import uuid
from datetime import UTC
from typing import Any, cast

from celery.exceptions import SoftTimeLimitExceeded
from kombu import exceptions as kombu_exceptions
from sqlalchemy.exc import SQLAlchemyError

from app.database import async_session
from app.tasks import celery_app
from app.tasks.base import OrgScopedTask, SweepTask

logger = logging.getLogger(__name__)


def _run_async(coro):
    """Run an async coroutine from a synchronous Celery task.

    In a worker there is no running loop, so a fresh one runs the coroutine.
    With ``task_always_eager`` the task body runs inside the caller -- for an
    HTTP route that is inside the server's running event loop, where a second
    ``run_until_complete`` on this thread is impossible. Then the coroutine
    runs on its own loop in a helper thread (with a copy of the caller's
    context, so the task's tenant bypass carries over) and the caller waits.
    """
    try:
        asyncio.get_running_loop()
    except RuntimeError:
        loop = asyncio.new_event_loop()
        try:
            return loop.run_until_complete(coro)
        finally:
            loop.close()

    ctx = contextvars.copy_context()
    outcome: dict[str, Any] = {}

    def _target() -> None:
        try:
            outcome["value"] = ctx.run(asyncio.run, coro)
        except BaseException as exc:  # re-raised in the caller's thread
            outcome["error"] = exc

    worker = threading.Thread(target=_target, name="agent-task-eager", daemon=True)
    worker.start()
    worker.join()
    if "error" in outcome:
        raise outcome["error"]
    return outcome.get("value")


def _session_factory():  # type: ignore[no-untyped-def]
    """The session factory the agent tasks open their sessions with."""
    return async_session()


# ---------------------------------------------------------------------------
# Enqueue / revoke (emergency stop support)
# ---------------------------------------------------------------------------


def revoke_celery_tasks(celery_task_ids: list[str]) -> None:
    """Revoke queued agent messages without terminating running ones.

    ``terminate=False`` discards messages that have not started. Running
    work is stopped cooperatively instead: the runners re-read the row and
    the org kill switch between steps (``agent_system.cancellation``).
    """
    if celery_task_ids:
        celery_app.control.revoke(celery_task_ids, terminate=False)


class AgentQueueUnavailable(Exception):
    """The Celery broker refused or could not take the message."""


async def enqueue_agent_task(db: Any, task: Any, user_role: str = "viewer") -> str:
    """Queue an AgentTask for the worker under a known Celery task id.

    The id is stored on the row and **committed** before the message is sent,
    so the emergency stop can always revoke it and a worker that picks the
    message up at once finds the row. Refuses (EmergencyStopActive) while the
    org is stopped. Raises ``AgentQueueUnavailable`` when the broker cannot
    take the message (the row keeps its id; the caller decides its status).

    With ``task_always_eager`` the task runs before this returns; the caller
    should refresh the row to see its outcome.
    """
    from app.modules.agent_system.cancellation import celery_task_id_for_task, ensure_org_not_stopped

    await ensure_org_not_stopped(db, task.org_id)
    celery_id = celery_task_id_for_task(task.id)
    task.celery_task_id = celery_id
    await db.commit()
    try:
        execute_agent_task.apply_async(
            args=[str(task.id), user_role],
            kwargs={"org_id": str(task.org_id)},
            task_id=celery_id,
            # The Celery id is reused when a task is re-run; a fresh key per
            # enqueue keeps a re-run from looking like a redelivery.
            headers={"idempotency_key": f"{celery_id}:{uuid.uuid4()}"},
        )
    except (OSError, kombu_exceptions.OperationalError, kombu_exceptions.KombuError) as exc:
        logger.error("Could not enqueue agent task %s: %s", task.id, exc)
        raise AgentQueueUnavailable(str(exc)) from exc
    return celery_id


async def enqueue_agent_workflow(db: Any, workflow: Any, user_role: str = "viewer") -> str:
    """Queue an AgentWorkflow for the worker under a known Celery task id (see enqueue_agent_task)."""
    from app.modules.agent_system.cancellation import celery_task_id_for_workflow, ensure_org_not_stopped

    await ensure_org_not_stopped(db, workflow.org_id)
    celery_id = celery_task_id_for_workflow(workflow.id)
    workflow.celery_task_id = celery_id
    await db.commit()
    try:
        execute_agent_workflow.apply_async(
            args=[str(workflow.id), user_role],
            kwargs={"org_id": str(workflow.org_id)},
            task_id=celery_id,
            # Resuming a paused workflow reuses its Celery id (see above).
            headers={"idempotency_key": f"{celery_id}:{uuid.uuid4()}"},
        )
    except (OSError, kombu_exceptions.OperationalError, kombu_exceptions.KombuError) as exc:
        logger.error("Could not enqueue agent workflow %s: %s", workflow.id, exc)
        raise AgentQueueUnavailable(str(exc)) from exc
    return celery_id


@celery_app.task(
    name="agent_system.execute_task",
    base=OrgScopedTask,
    bind=True,
    max_retries=2,
    default_retry_delay=30,
    acks_late=True,
    soft_time_limit=1800,
    time_limit=3600,
)
def execute_agent_task(self, task_id: str, user_role: str = "viewer", org_id: str | None = None) -> dict[str, Any]:
    """Execute an agent task asynchronously.

    Args:
        task_id: UUID string of the AgentTask to execute.
        user_role: Role of the user who created the task.
        org_id: The task's organization (required: OrgScopedTask refuses a
            call without it). The row is loaded by ``(id, org_id)``, so a
            mismatched pair finds nothing.

    Returns:
        Dict with task_id, status, and optional error.
    """
    return cast("dict[str, Any]", _run_async(_execute_agent_task_async(task_id, user_role, str(org_id))))


async def _execute_agent_task_async(task_id: str, user_role: str, org_id: str) -> dict[str, Any]:
    from sqlalchemy import select

    from app.modules.agent_system.cancellation import cancel_task_if_active, is_org_stopped
    from app.modules.agent_system.executor import TaskExecutor
    from app.modules.agent_system.models import AgentTask, TaskStatus

    async with _session_factory() as db:
        try:
            # AgentTask is not a TenantModel: filter by org explicitly.
            result = await db.execute(
                select(AgentTask).where(AgentTask.id == uuid.UUID(task_id), AgentTask.org_id == uuid.UUID(org_id))
            )
            task = result.scalar_one_or_none()

            if task is None:
                return {"task_id": task_id, "status": "not_found", "error": "Task not found"}

            if task.status not in (TaskStatus.PENDING, TaskStatus.RUNNING):
                return {
                    "task_id": task_id,
                    "status": task.status.value,
                    "error": f"Task is not in executable state: {task.status.value}",
                }

            if await is_org_stopped(db, task.org_id):
                await cancel_task_if_active(db, task)
                await db.commit()
                return {
                    "task_id": task_id,
                    "status": task.status.value,
                    "error": "Emergency stop is active for this organization",
                }

            executor = TaskExecutor(db)
            task = await executor.execute(task, user_role=user_role)

            await db.commit()

            return {
                "task_id": task_id,
                "status": task.status.value,
                "tokens_used": task.tokens_used,
                "cost_usd": task.cost_usd,
                "quality_score": task.quality_score,
            }

        except SQLAlchemyError as exc:
            await db.rollback()
            logger.error("Database error executing agent task %s: %s", task_id, exc, exc_info=True)
            await _mark_task_failed(db, task_id, org_id, "Execution error: database error")
            return {
                "task_id": task_id,
                "status": "failed",
                "error": str(exc),
            }
        except (ValueError, TypeError) as exc:
            await db.rollback()
            logger.error("Validation error executing agent task %s: %s", task_id, exc, exc_info=True)
            await _mark_task_failed(db, task_id, org_id, f"Execution error: {exc}")
            return {
                "task_id": task_id,
                "status": "failed",
                "error": str(exc),
            }
        except SoftTimeLimitExceeded:
            await db.rollback()
            logger.warning("Agent task %s hit soft time limit, cleaning up", task_id)
            await _mark_task_failed(db, task_id, org_id, "Execution error: time limit exceeded")
            raise
        except Exception as exc:
            await db.rollback()
            logger.error("Unexpected error executing agent task %s: %s", task_id, exc, exc_info=True)
            await _mark_task_failed(db, task_id, org_id, "Execution error: unexpected error")
            return {
                "task_id": task_id,
                "status": "failed",
                "error": str(exc),
            }


async def _mark_task_failed(db: Any, task_id: str, org_id: str, message: str) -> None:
    """Best effort: a run that crashed must not leave its row RUNNING forever.

    Conditional on the row still being PENDING/RUNNING, so a cancel wins.
    """
    from datetime import datetime

    from sqlalchemy import update

    from app.modules.agent_system.cancellation import ACTIVE_TASK_STATUSES
    from app.modules.agent_system.models import AgentTask, TaskStatus

    try:
        await db.execute(
            update(AgentTask)
            .where(
                AgentTask.id == uuid.UUID(task_id),
                AgentTask.org_id == uuid.UUID(org_id),
                AgentTask.status.in_(ACTIVE_TASK_STATUSES),
            )
            .values(status=TaskStatus.FAILED, error_message=message[:1000], completed_at=datetime.now(UTC))
            .execution_options(synchronize_session=False)
        )
        await db.commit()
    except Exception:
        await db.rollback()
        logger.error("Could not mark agent task %s failed", task_id, exc_info=True)


@celery_app.task(
    name="agent_system.execute_workflow",
    base=OrgScopedTask,
    bind=True,
    max_retries=1,
    default_retry_delay=60,
    acks_late=True,
    soft_time_limit=1800,
    time_limit=3600,
)
def execute_agent_workflow(
    self,
    workflow_id: str,
    user_role: str = "viewer",
    org_id: str | None = None,
) -> dict[str, Any]:
    """Execute a workflow asynchronously.

    Args:
        workflow_id: UUID string of the AgentWorkflow to execute.
        user_role: Role of the user who created the workflow.
        org_id: The workflow's organization (required; see execute_agent_task).

    Returns:
        Dict with workflow_id, status, and optional error.
    """
    return cast("dict[str, Any]", _run_async(_execute_agent_workflow_async(workflow_id, user_role, str(org_id))))


async def _execute_agent_workflow_async(
    workflow_id: str,
    user_role: str,
    org_id: str,
) -> dict[str, Any]:
    from sqlalchemy import select

    from app.modules.agent_system.cancellation import cancel_workflow_if_active, is_org_stopped
    from app.modules.agent_system.models import AgentWorkflow, WorkflowStatus
    from app.modules.agent_system.workflow_engine import WorkflowEngine

    async with _session_factory() as db:
        try:
            result = await db.execute(
                select(AgentWorkflow).where(
                    AgentWorkflow.id == uuid.UUID(workflow_id), AgentWorkflow.org_id == uuid.UUID(org_id)
                )
            )
            workflow = result.scalar_one_or_none()

            if workflow is None:
                return {
                    "workflow_id": workflow_id,
                    "status": "not_found",
                    "error": "Workflow not found",
                }

            if await is_org_stopped(db, workflow.org_id):
                await cancel_workflow_if_active(db, workflow)
                await db.commit()
                return {
                    "workflow_id": workflow_id,
                    "status": workflow.status.value,
                    "error": "Emergency stop is active for this organization",
                }

            engine = WorkflowEngine(db)

            if workflow.status == WorkflowStatus.DRAFT:
                workflow = await engine.start_workflow(workflow, user_role=user_role)
            elif workflow.status in (WorkflowStatus.RUNNING, WorkflowStatus.PAUSED):
                workflow = await engine.resume_workflow(workflow, user_role=user_role)
            else:
                return {
                    "workflow_id": workflow_id,
                    "status": workflow.status.value,
                    "error": f"Workflow cannot be executed in state: {workflow.status.value}",
                }

            await db.commit()

            return {
                "workflow_id": workflow_id,
                "status": workflow.status.value,
                "current_step": workflow.current_step_index,
                "total_steps": len(workflow.steps or []),
            }

        except SQLAlchemyError as exc:
            await db.rollback()
            logger.error("Database error executing workflow %s: %s", workflow_id, exc, exc_info=True)
            return {
                "workflow_id": workflow_id,
                "status": "failed",
                "error": str(exc),
            }
        except (ValueError, TypeError) as exc:
            await db.rollback()
            logger.error("Validation error executing workflow %s: %s", workflow_id, exc, exc_info=True)
            return {
                "workflow_id": workflow_id,
                "status": "failed",
                "error": str(exc),
            }
        except SoftTimeLimitExceeded:
            await db.rollback()
            logger.warning("Workflow %s hit soft time limit, cleaning up", workflow_id)
            raise
        except Exception as exc:
            await db.rollback()
            logger.error("Unexpected error executing workflow %s: %s", workflow_id, exc, exc_info=True)
            return {
                "workflow_id": workflow_id,
                "status": "failed",
                "error": str(exc),
            }


@celery_app.task(
    name="agent_system.reset_daily_budgets",
    base=SweepTask,
    sweep_reason="reset every org's daily agent budget counters",
    bind=True,
    soft_time_limit=60,
    time_limit=120,
)
def reset_daily_budgets(self) -> dict[str, Any]:
    """Periodic task to reset daily budget counters.

    Intended to be scheduled via Celery Beat (e.g., daily at midnight UTC).
    """
    return cast("dict[str, Any]", _run_async(_reset_daily_budgets_async()))


async def _reset_daily_budgets_async() -> dict[str, Any]:
    from datetime import datetime

    from sqlalchemy import update

    from app.modules.agent_system.models import AgentBudget

    async with _session_factory() as db:
        try:
            result = await db.execute(
                update(AgentBudget).values(
                    tokens_used_today=0,
                    usd_used_today=0.0,
                    last_reset_daily=datetime.now(UTC),
                )
            )
            await db.commit()
            return {"reset": True, "count": result.rowcount}
        except SQLAlchemyError as exc:
            await db.rollback()
            logger.error("Database error resetting daily budgets: %s", exc, exc_info=True)
            return {"reset": False, "error": str(exc)}


@celery_app.task(
    name="agent_system.reset_monthly_budgets",
    base=SweepTask,
    sweep_reason="reset every org's monthly agent budget counters",
    bind=True,
    soft_time_limit=60,
    time_limit=120,
)
def reset_monthly_budgets(self) -> dict[str, Any]:
    """Periodic task to reset monthly budget counters.

    Intended to be scheduled via Celery Beat (e.g., 1st of each month).
    """
    return cast("dict[str, Any]", _run_async(_reset_monthly_budgets_async()))


async def _reset_monthly_budgets_async() -> dict[str, Any]:
    from datetime import datetime

    from sqlalchemy import update

    from app.modules.agent_system.models import AgentBudget

    async with _session_factory() as db:
        try:
            result = await db.execute(
                update(AgentBudget).values(
                    usd_used_this_month=0.0,
                    last_reset_monthly=datetime.now(UTC),
                )
            )
            await db.commit()
            return {"reset": True, "count": result.rowcount}
        except SQLAlchemyError as exc:
            await db.rollback()
            logger.error("Database error resetting monthly budgets: %s", exc, exc_info=True)
            return {"reset": False, "error": str(exc)}
