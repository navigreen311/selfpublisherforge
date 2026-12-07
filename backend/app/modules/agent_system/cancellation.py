"""Cooperative cancellation for agent work (the emergency stop's teeth).

The emergency stop used to write CANCELLED onto rows and nothing else: the
simulated runner kept sleeping through its steps and then overwrote CANCELLED
with its own final status, and the real executor and workflow engine never
looked at the row again once they had loaded it.

This module is what every runner now uses instead:

* ``is_org_stopped`` / ``ensure_org_not_stopped`` read the per-org kill switch
  (``AgentOrgControl``). While it is on, nothing new may start.
* ``task_should_stop`` / ``workflow_should_stop`` re-read the row's status
  from the database (a column select, so the session's identity map cannot
  hand back a stale value) plus the org switch. Runners call them between
  steps and exit when they say stop.
* ``transition_task`` / ``transition_workflow`` are the only way a runner
  writes a status. They are conditional updates (``WHERE status IN (...)``),
  so a row someone else has cancelled is never moved out of CANCELLED — the
  update simply matches no row, and the caller re-reads what is there.

Celery tasks for agent work are enqueued with a known task id that is stored
on the row (``celery_task_id``), so the emergency stop can revoke exactly the
queued messages that belong to the stopped organization.
"""

from __future__ import annotations

import uuid
from collections.abc import Iterable
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.agent_system.models import (
    AgentOrgControl,
    AgentTask,
    AgentWorkflow,
    TaskStatus,
    WorkflowStatus,
)

STOP_MESSAGE = "Emergency stop activated"

# Statuses a runner may still move a task out of. CANCELLED is deliberately
# absent: nothing a runner does can take a task out of CANCELLED.
ACTIVE_TASK_STATUSES: tuple[TaskStatus, ...] = (TaskStatus.PENDING, TaskStatus.RUNNING)
ACTIVE_WORKFLOW_STATUSES: tuple[WorkflowStatus, ...] = (WorkflowStatus.RUNNING, WorkflowStatus.PAUSED)


class EmergencyStopActive(AppException):
    """Raised when new agent work is requested while the org is stopped."""

    def __init__(self) -> None:
        super().__init__(
            status_code=409,
            code="AGENT_EMERGENCY_STOP_ACTIVE",
            message=(
                "The agent emergency stop is active for this organization. "
                "An owner or admin must resume agents before new work can start."
            ),
        )


def celery_task_id_for_task(task_id: uuid.UUID | str) -> str:
    """The Celery task id used when an AgentTask is enqueued."""
    return f"agent-task-{task_id}"


def celery_task_id_for_workflow(workflow_id: uuid.UUID | str) -> str:
    """The Celery task id used when an AgentWorkflow is enqueued."""
    return f"agent-workflow-{workflow_id}"


# ---------------------------------------------------------------------------
# Org-level kill switch
# ---------------------------------------------------------------------------


async def is_org_stopped(db: AsyncSession, org_id: uuid.UUID) -> bool:
    """True while the emergency stop is active for ``org_id``."""
    result = await db.execute(select(AgentOrgControl.emergency_stop_active).where(AgentOrgControl.org_id == org_id))
    return bool(result.scalar_one_or_none())


async def ensure_org_not_stopped(db: AsyncSession, org_id: uuid.UUID) -> None:
    """Raise ``EmergencyStopActive`` (HTTP 409) if the org is stopped."""
    if await is_org_stopped(db, org_id):
        raise EmergencyStopActive()


async def get_org_control(db: AsyncSession, org_id: uuid.UUID) -> AgentOrgControl | None:
    result = await db.execute(select(AgentOrgControl).where(AgentOrgControl.org_id == org_id))
    return result.scalar_one_or_none()


async def set_org_stopped(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    stopped: bool,
    actor_id: uuid.UUID,
) -> AgentOrgControl:
    """Turn the org's kill switch on or off. Returns the control row."""
    control = await get_org_control(db, org_id)
    if control is None:
        control = AgentOrgControl(org_id=org_id, emergency_stop_active=False)
        db.add(control)
    now = datetime.now(UTC)
    control.emergency_stop_active = stopped
    if stopped:
        control.stopped_at = now
        control.stopped_by = actor_id
    else:
        control.resumed_at = now
        control.resumed_by = actor_id
    await db.flush()
    return control


# ---------------------------------------------------------------------------
# Task checkpoints and guarded transitions
# ---------------------------------------------------------------------------


async def _current_task_status(db: AsyncSession, task_id: uuid.UUID) -> TaskStatus | None:
    result = await db.execute(select(AgentTask.status).where(AgentTask.id == task_id))
    return result.scalar_one_or_none()


async def task_should_stop(db: AsyncSession, task: AgentTask) -> bool:
    """Checkpoint: should the runner executing ``task`` stop now?

    True when the row is gone, has been cancelled, or the org is stopped.
    """
    current = await _current_task_status(db, task.id)
    if current is None or current == TaskStatus.CANCELLED:
        return True
    return await is_org_stopped(db, task.org_id)


async def transition_task(
    db: AsyncSession,
    task: AgentTask,
    new_status: TaskStatus,
    *,
    from_statuses: Iterable[TaskStatus] = (TaskStatus.RUNNING,),
    **values: Any,
) -> bool:
    """Move ``task`` to ``new_status`` only if it is still in ``from_statuses``.

    Pending ORM changes are flushed first. The update is conditional, so a
    concurrent cancel wins: the update matches no row and returns False.
    Either way the status and the columns written here are refreshed from
    the database afterwards, so the caller always sees the real status.
    Other attributes are left alone (callers that write results set them on
    the ORM object after a successful transition, while the row is locked).
    """
    allowed = [s for s in from_statuses if s != TaskStatus.CANCELLED]
    await db.flush()
    result = await db.execute(
        update(AgentTask)
        .where(AgentTask.id == task.id, AgentTask.org_id == task.org_id, AgentTask.status.in_(allowed))
        .values(status=new_status, **values)
        .execution_options(synchronize_session=False)
    )
    await db.refresh(task, attribute_names=["status", *values])
    return bool(getattr(result, "rowcount", 0) == 1)


async def cancel_task_if_active(db: AsyncSession, task: AgentTask, reason: str = STOP_MESSAGE) -> None:
    """Mark ``task`` CANCELLED unless it already reached a terminal status.

    A task the emergency stop already cancelled keeps its original message.
    """
    await transition_task(
        db,
        task,
        TaskStatus.CANCELLED,
        from_statuses=ACTIVE_TASK_STATUSES,
        error_message=reason,
        completed_at=datetime.now(UTC),
    )


# ---------------------------------------------------------------------------
# Workflow checkpoints and guarded transitions
# ---------------------------------------------------------------------------


async def workflow_should_stop(db: AsyncSession, workflow: AgentWorkflow) -> bool:
    """Checkpoint: should the engine driving ``workflow`` stop now?"""
    result = await db.execute(select(AgentWorkflow.status).where(AgentWorkflow.id == workflow.id))
    current = result.scalar_one_or_none()
    if current is None or current == WorkflowStatus.CANCELLED:
        return True
    return await is_org_stopped(db, workflow.org_id)


async def transition_workflow(
    db: AsyncSession,
    workflow: AgentWorkflow,
    new_status: WorkflowStatus,
    *,
    from_statuses: Iterable[WorkflowStatus] = (WorkflowStatus.RUNNING,),
    **values: Any,
) -> bool:
    """Conditional status write for workflows; see ``transition_task``."""
    allowed = [s for s in from_statuses if s != WorkflowStatus.CANCELLED]
    await db.flush()
    result = await db.execute(
        update(AgentWorkflow)
        .where(
            AgentWorkflow.id == workflow.id,
            AgentWorkflow.org_id == workflow.org_id,
            AgentWorkflow.status.in_(allowed),
        )
        .values(status=new_status, **values)
        .execution_options(synchronize_session=False)
    )
    await db.refresh(workflow, attribute_names=["status", *values])
    return bool(getattr(result, "rowcount", 0) == 1)


async def cancel_workflow_if_active(db: AsyncSession, workflow: AgentWorkflow, reason: str = STOP_MESSAGE) -> None:
    await transition_workflow(
        db,
        workflow,
        WorkflowStatus.CANCELLED,
        from_statuses=(*ACTIVE_WORKFLOW_STATUSES, WorkflowStatus.DRAFT),
        error_message=reason,
        completed_at=datetime.now(UTC),
    )
