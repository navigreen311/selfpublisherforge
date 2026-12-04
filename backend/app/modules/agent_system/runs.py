"""Running agent tasks over HTTP: enqueue, report, stream, stop (P-02, T-008).

The HTTP create/run routes used to call a simulated runner that slept through
canned "steps", returned canned text and charged a fixed cost. They now hand
the task to the real ``TaskExecutor`` through the Celery task
``agent_system.execute_task`` (``enqueue_agent_task``), with the message id
stored on the row so the emergency stop can revoke it. Everything the API
reports -- status, progress, output, tokens, cost -- is read from the row.

Progress is coarse because the executor's work is one LLM call: 0 while
pending, 50 while running, 100 once the task reached a terminal or
awaiting-approval status.
"""

from __future__ import annotations

import asyncio
import json
import logging
import time
import uuid
from collections.abc import AsyncGenerator
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.modules.agent_system.audit import record_audit
from app.modules.agent_system.cancellation import ACTIVE_TASK_STATUSES, transition_task
from app.modules.agent_system.governance import revoke_queued_work
from app.modules.agent_system.models import AgentTask, AuditAction, TaskStatus

logger = logging.getLogger(__name__)

# Statuses after which the executor will not touch the row again.
FINISHED_STATUSES: frozenset[TaskStatus] = frozenset(
    {
        TaskStatus.AWAITING_APPROVAL,
        TaskStatus.APPROVED,
        TaskStatus.REJECTED,
        TaskStatus.COMPLETED,
        TaskStatus.FAILED,
        TaskStatus.CANCELLED,
    }
)

# SSE polling: how often the row is re-read, how long a stream may stay open,
# and how often a keep-alive comment is sent while nothing changes.
STREAM_POLL_SECONDS = 1.0
STREAM_MAX_SECONDS = 15 * 60
STREAM_HEARTBEAT_SECONDS = 15.0


class AgentQueueUnavailableError(AppException):
    """The task queue could not take the task (503); the task is marked FAILED."""

    def __init__(self) -> None:
        super().__init__(
            status_code=503,
            code="AGENT_QUEUE_UNAVAILABLE",
            message="The agent task queue is unavailable; the task was not started. Try again later.",
        )


def progress_for(status: TaskStatus) -> int:
    if status == TaskStatus.PENDING:
        return 0
    if status == TaskStatus.RUNNING:
        return 50
    return 100


def _output_text(task: AgentTask) -> str | None:
    data = task.output_data or {}
    text = data.get("text")
    return text if isinstance(text, str) else None


def _execution_seconds(task: AgentTask) -> int | None:
    if task.started_at is None:
        return None
    started = task.started_at if task.started_at.tzinfo else task.started_at.replace(tzinfo=UTC)
    end = task.completed_at or datetime.now(UTC)
    end = end if end.tzinfo else end.replace(tzinfo=UTC)
    return max(0, int((end - started).total_seconds()))


def task_steps(task: AgentTask) -> list[dict[str, Any]]:
    """The run's real phases, derived from the row (no simulated step names)."""
    status = task.status
    queued = {"name": "Queued", "status": "complete" if status != TaskStatus.PENDING else "running", "output": None}
    if status == TaskStatus.PENDING:
        run_state = "pending"
    elif status == TaskStatus.RUNNING:
        run_state = "running"
    elif status == TaskStatus.CANCELLED:
        run_state = "cancelled"
    elif status == TaskStatus.FAILED:
        run_state = "failed"
    else:
        run_state = "complete"
    run = {"name": "Generating with the LLM", "status": run_state, "output": task.error_message}
    return [queued, run]


def execution_payload(task: AgentTask) -> dict[str, Any]:
    """Fields of ``TaskExecutionResponse``, all read from the row."""
    return {
        "task_id": task.id,
        "status": task.status.value,
        "progress": progress_for(task.status),
        "steps": task_steps(task),
        "output": _output_text(task),
        "tokens_used": task.tokens_used or 0,
        "cost": float(task.cost_usd or 0),
        "execution_time_seconds": _execution_seconds(task),
    }


async def start_task_run(db: AsyncSession, task: AgentTask, *, user_role: str) -> AgentTask:
    """Hand ``task`` to the real executor through Celery and return the fresh row.

    The row (with its Celery id) is committed before the message is sent. With
    a broker, the task is usually still PENDING when this returns; with
    ``task_always_eager`` it has already run. If the broker cannot take the
    message, the task is marked FAILED and ``AgentQueueUnavailableError`` (503)
    is raised.
    """
    from app.tasks.agent_system import AgentQueueUnavailable, enqueue_agent_task

    try:
        await enqueue_agent_task(db, task, user_role=user_role)
    except AgentQueueUnavailable:
        await transition_task(
            db,
            task,
            TaskStatus.FAILED,
            from_statuses=ACTIVE_TASK_STATUSES,
            error_message="The agent task queue was unavailable; the task never started.",
            completed_at=datetime.now(UTC),
        )
        await db.commit()
        raise AgentQueueUnavailableError() from None
    # An eager run wrote through its own session: drop what this one cached.
    await db.refresh(task)
    return task


async def _read_task(db: AsyncSession, task_id: uuid.UUID, org_id: uuid.UUID) -> AgentTask | None:
    result = await db.execute(
        select(AgentTask)
        .where(AgentTask.id == task_id, AgentTask.org_id == org_id)
        .execution_options(populate_existing=True)
    )
    return result.scalar_one_or_none()


def _sse(payload: dict[str, Any]) -> str:
    return f"data: {json.dumps(payload, default=str)}\n\n"


async def stream_task_progress(
    db: AsyncSession,
    task_id: uuid.UUID,
    org_id: uuid.UUID,
    *,
    poll_seconds: float = STREAM_POLL_SECONDS,
    max_seconds: float = STREAM_MAX_SECONDS,
) -> AsyncGenerator[str, None]:
    """Server-Sent Events following the row until the task finishes.

    Events: ``started`` (current status and progress), ``progress`` on every
    status change, then exactly one of ``completed`` (with the real output),
    ``failed`` (with the error), ``cancelled``, or ``timeout`` if the stream
    outlives ``max_seconds``.
    """
    task = await _read_task(db, task_id, org_id)
    if task is None:
        yield _sse({"error": "Task not found"})
        return

    yield _sse({"event": "started", "status": task.status.value, "progress": progress_for(task.status)})
    deadline = time.monotonic() + max_seconds
    last_status = task.status
    last_beat = time.monotonic()
    while True:
        if task.status in FINISHED_STATUSES:
            yield _sse(_final_event(task))
            return
        if time.monotonic() >= deadline:
            yield _sse({"event": "timeout", "status": task.status.value, "progress": progress_for(task.status)})
            return
        await asyncio.sleep(poll_seconds)
        refreshed = await _read_task(db, task_id, org_id)
        if refreshed is None:
            yield _sse({"event": "cancelled", "progress": progress_for(last_status)})
            return
        task = refreshed
        if task.status != last_status:
            last_status = task.status
            last_beat = time.monotonic()
            yield _sse({"event": "progress", "status": task.status.value, "progress": progress_for(task.status)})
        elif time.monotonic() - last_beat >= STREAM_HEARTBEAT_SECONDS:
            last_beat = time.monotonic()
            yield ": keep-alive\n\n"


def _final_event(task: AgentTask) -> dict[str, Any]:
    if task.status == TaskStatus.CANCELLED:
        return {"event": "cancelled", "status": task.status.value, "progress": 100, "error": task.error_message}
    if task.status == TaskStatus.FAILED:
        return {"event": "failed", "status": task.status.value, "progress": 100, "error": task.error_message}
    return {
        "event": "completed",
        "status": task.status.value,
        "progress": 100,
        "output": _output_text(task),
        "tokens_used": task.tokens_used or 0,
        "cost": float(task.cost_usd or 0),
    }


async def stop_task(
    db: AsyncSession,
    task_id: uuid.UUID,
    org_id: uuid.UUID,
    *,
    actor_id: uuid.UUID,
    ip_address: str | None = None,
) -> AgentTask | None:
    """Stop one task: CANCELLED if still pending/running, and revoke its queued message.

    A running executor notices at its next checkpoint and keeps CANCELLED.
    Returns None when the task does not exist in this org.
    """
    task = await _read_task(db, task_id, org_id)
    if task is None:
        return None
    stopped = await transition_task(
        db,
        task,
        TaskStatus.CANCELLED,
        from_statuses=ACTIVE_TASK_STATUSES,
        error_message="Task stopped by user",
        completed_at=datetime.now(UTC),
    )
    if stopped:
        if task.celery_task_id:
            await revoke_queued_work([task.celery_task_id])
        await record_audit(
            db,
            org_id=org_id,
            action=AuditAction.TASK_CANCELLED,
            actor_id=actor_id,
            resource_type="agent_task",
            resource_id=task.id,
            details={"reason": "stopped by user"},
            ip_address=ip_address,
        )
        await db.commit()
        await db.refresh(task)
    return task
