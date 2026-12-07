"""Governance layer for the Agent System.

Handles permission enforcement, budget checking, quality SLA validation,
and emergency stop.
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from datetime import UTC, datetime, timedelta

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit as record_platform_audit
from app.modules.agent_system.audit import record_audit
from app.modules.agent_system.cancellation import STOP_MESSAGE, is_org_stopped, set_org_stopped
from app.modules.agent_system.models import (
    Agent,
    AgentBudget,
    AgentTask,
    AgentWorkflow,
    AuditAction,
    PermissionLevel,
    TaskStatus,
    WorkflowStatus,
)

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Permission enforcement
# ---------------------------------------------------------------------------


class PermissionDenied(Exception):
    """Raised when an action is not permitted by the governance layer."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class BudgetExceeded(Exception):
    """Raised when a budget limit would be exceeded."""

    def __init__(self, message: str):
        self.message = message
        super().__init__(message)


class QualityBelowSLA(Exception):
    """Raised when output quality does not meet the SLA threshold."""

    def __init__(self, message: str, score: float, threshold: float):
        self.message = message
        self.score = score
        self.threshold = threshold
        super().__init__(message)


def check_permission(
    agent: Agent,
    action: str,
    *,
    user_role: str = "viewer",
) -> bool:
    """Check whether the agent's permission level allows the given action.

    Returns True if permitted, raises PermissionDenied otherwise.
    """
    try:
        level = agent.permission_level

        if not agent.is_enabled:
            raise PermissionDenied(f"Agent '{agent.name}' is currently disabled.")

        if action == "execute_auto":
            if level in (PermissionLevel.DRAFT_ONLY, PermissionLevel.SUGGEST):
                raise PermissionDenied(
                    f"Agent '{agent.name}' has permission level '{level.value}' "
                    "which does not allow autonomous execution."
                )
            if level == PermissionLevel.AUTO_EXECUTE_HIGH and user_role not in ("admin", "owner"):
                raise PermissionDenied("Auto-execute (high risk) requires admin or owner role.")
            if level == PermissionLevel.FULL_AUTONOMOUS and user_role not in ("admin", "owner"):
                raise PermissionDenied("Full autonomous requires admin or owner role.")

        if action == "approve":
            # Draft-only and suggest both require human approval
            if level in (
                PermissionLevel.AUTO_EXECUTE_LOW,
                PermissionLevel.AUTO_EXECUTE_HIGH,
                PermissionLevel.FULL_AUTONOMOUS,
            ):
                # Auto-approve is valid
                pass

        return True
    except PermissionDenied:
        raise
    except (AttributeError, TypeError):
        logger.exception(
            "Permission check failed for agent '%s' action '%s' (role=%s) — denying by default",
            agent.name,
            action,
            user_role,
        )
        return False  # Fail closed: deny permission on error


def requires_approval(agent: Agent) -> bool:
    """Check whether tasks from this agent need explicit human approval."""
    return agent.permission_level in (
        PermissionLevel.DRAFT_ONLY,
        PermissionLevel.SUGGEST,
    )


# ---------------------------------------------------------------------------
# Budget checking
# ---------------------------------------------------------------------------


async def check_budget(
    db: AsyncSession,
    agent: Agent,
    estimated_tokens: int = 0,
    estimated_cost: float = 0.0,
) -> AgentBudget:
    """Check if the agent's budget allows the estimated usage.

    Returns the budget record, raises BudgetExceeded if over limit.
    Also handles daily/monthly reset logic.
    """
    result = await db.execute(select(AgentBudget).where(AgentBudget.agent_id == agent.id))
    budget = result.scalar_one_or_none()

    if budget is None:
        # Create a default budget
        budget = AgentBudget(
            org_id=agent.org_id,
            agent_id=agent.id,
        )
        db.add(budget)
        await db.flush()
        await db.refresh(budget)

    now = datetime.now(UTC)

    # Helper: ensure datetime is timezone-aware (SQLite strips tzinfo)
    def _aware(dt: datetime | None) -> datetime | None:
        if dt is not None and dt.tzinfo is None:
            return dt.replace(tzinfo=UTC)
        return dt

    # Daily reset
    last_daily = _aware(budget.last_reset_daily)
    if last_daily is None or (now - last_daily) > timedelta(days=1):
        budget.tokens_used_today = 0
        budget.usd_used_today = 0.0
        budget.last_reset_daily = now

    # Monthly reset
    last_monthly = _aware(budget.last_reset_monthly)
    if last_monthly is None or (now - last_monthly) > timedelta(days=30):
        budget.usd_used_this_month = 0.0
        budget.last_reset_monthly = now

    # Check daily token limit
    if budget.daily_token_limit > 0 and budget.tokens_used_today + estimated_tokens > budget.daily_token_limit:
        raise BudgetExceeded(
            f"Daily token limit exceeded. Used: {budget.tokens_used_today}, "
            f"Limit: {budget.daily_token_limit}, Estimated: {estimated_tokens}"
        )

    # Check daily USD limit
    if budget.daily_usd_limit > 0 and budget.usd_used_today + estimated_cost > budget.daily_usd_limit:
        raise BudgetExceeded(
            f"Daily USD limit exceeded. Used: ${budget.usd_used_today:.4f}, "
            f"Limit: ${budget.daily_usd_limit:.2f}, Estimated: ${estimated_cost:.4f}"
        )

    # Check monthly USD limit
    if budget.monthly_usd_limit > 0 and budget.usd_used_this_month + estimated_cost > budget.monthly_usd_limit:
        raise BudgetExceeded(
            f"Monthly USD limit exceeded. Used: ${budget.usd_used_this_month:.4f}, "
            f"Limit: ${budget.monthly_usd_limit:.2f}, Estimated: ${estimated_cost:.4f}"
        )

    await db.flush()
    return budget


async def record_usage(
    db: AsyncSession,
    agent_id: uuid.UUID,
    tokens_used: int,
    cost_usd: float,
) -> AgentBudget:
    """Record token/cost usage against the agent's budget."""
    result = await db.execute(select(AgentBudget).where(AgentBudget.agent_id == agent_id))
    budget = result.scalar_one_or_none()

    if budget is None:
        return budget  # type: ignore[return-value]

    budget.tokens_used_today += tokens_used
    budget.usd_used_today += cost_usd
    budget.usd_used_this_month += cost_usd
    budget.total_tokens_used += tokens_used
    budget.total_usd_used += cost_usd

    await db.flush()
    return budget


# ---------------------------------------------------------------------------
# Quality SLA validation
# ---------------------------------------------------------------------------

DEFAULT_QUALITY_THRESHOLD = 0.7


def validate_quality(
    quality_score: float,
    threshold: float = DEFAULT_QUALITY_THRESHOLD,
) -> bool:
    """Validate that output quality meets the SLA threshold.

    Returns True if quality is acceptable, raises QualityBelowSLA otherwise.
    """
    if quality_score < threshold:
        raise QualityBelowSLA(
            f"Quality score {quality_score:.2f} is below threshold {threshold:.2f}",
            score=quality_score,
            threshold=threshold,
        )
    return True


# ---------------------------------------------------------------------------
# Emergency stop
# ---------------------------------------------------------------------------


# Celery's revoke is a broker broadcast. The database cancel is authoritative
# (a revoked-too-late message finds its row CANCELLED and exits), so a broker
# that is slow or down must not hold up or fail the stop itself.
REVOKE_TIMEOUT_SECONDS = 5.0


async def revoke_queued_work(celery_task_ids: list[str]) -> int:
    """Revoke queued Celery messages for agent work. Returns how many were sent.

    Uses ``terminate=False``: a message not yet started is discarded by the
    workers; a message already running is left alone, because running work
    stops cooperatively at its next checkpoint (see ``cancellation``) and a
    terminate would kill it mid-write.
    """
    if not celery_task_ids:
        return 0
    from app.tasks.agent_system import revoke_celery_tasks

    try:
        await asyncio.wait_for(
            asyncio.to_thread(revoke_celery_tasks, celery_task_ids),
            timeout=REVOKE_TIMEOUT_SECONDS,
        )
    except Exception:
        logger.warning(
            "Emergency stop: revoking %d queued Celery message(s) failed; the rows are "
            "cancelled, so workers will skip them when they run",
            len(celery_task_ids),
            exc_info=True,
        )
        return 0
    return len(celery_task_ids)


async def emergency_stop(
    db: AsyncSession,
    org_id: uuid.UUID,
    actor_id: uuid.UUID,
    ip_address: str | None = None,
) -> tuple[int, int]:
    """Stop all agent work for one organization, and keep it stopped.

    1. Turns on the org's kill switch: new tasks/workflows are refused and
       running work cancels itself at its next checkpoint, until ``resume``.
    2. Cancels the org's pending/running/awaiting-approval tasks and its
       running/paused workflows (every query is scoped to ``org_id``).
    3. Revokes the queued Celery messages of exactly those rows.

    Returns (tasks_cancelled, workflows_cancelled).
    """
    await set_org_stopped(db, org_id, stopped=True, actor_id=actor_id)

    # Cancel running tasks
    task_result = await db.execute(
        update(AgentTask)
        .where(
            AgentTask.org_id == org_id,
            AgentTask.status.in_([TaskStatus.PENDING, TaskStatus.RUNNING, TaskStatus.AWAITING_APPROVAL]),
        )
        .values(
            status=TaskStatus.CANCELLED,
            error_message=STOP_MESSAGE,
            completed_at=datetime.now(UTC),
        )
        .returning(AgentTask.id, AgentTask.celery_task_id)
    )
    task_rows = task_result.all()
    cancelled_tasks = len(task_rows)

    # Cancel running workflows
    wf_result = await db.execute(
        update(AgentWorkflow)
        .where(
            AgentWorkflow.org_id == org_id,
            AgentWorkflow.status.in_([WorkflowStatus.RUNNING, WorkflowStatus.PAUSED]),
        )
        .values(
            status=WorkflowStatus.CANCELLED,
            error_message=STOP_MESSAGE,
            completed_at=datetime.now(UTC),
        )
        .returning(AgentWorkflow.id, AgentWorkflow.celery_task_id)
    )
    wf_rows = wf_result.all()
    cancelled_workflows = len(wf_rows)

    celery_ids = [row.celery_task_id for row in (*task_rows, *wf_rows) if row.celery_task_id]
    revoked = await revoke_queued_work(celery_ids)

    # Audit the emergency stop
    await record_audit(
        db,
        org_id=org_id,
        action=AuditAction.EMERGENCY_STOP,
        actor_id=actor_id,
        actor_type="user",
        resource_type="organization",
        resource_id=org_id,
        details={
            "tasks_cancelled": cancelled_tasks,
            "workflows_cancelled": cancelled_workflows,
            "celery_messages_revoked": revoked,
        },
        ip_address=ip_address,
    )
    # Platform audit log (P-00): the agent audit trail above is per-module;
    # this is the tamper-evident, append-only record.
    await record_platform_audit(
        db,
        actor_user_id=actor_id,
        org_id=org_id,
        action="agents.emergency_stop",
        target_type="organization",
        target_id=org_id,
        metadata={
            "tasks_cancelled": cancelled_tasks,
            "workflows_cancelled": cancelled_workflows,
            "celery_messages_revoked": revoked,
        },
        ip=ip_address,
    )

    await db.flush()
    return cancelled_tasks, cancelled_workflows


async def resume(
    db: AsyncSession,
    org_id: uuid.UUID,
    actor_id: uuid.UUID,
    ip_address: str | None = None,
) -> bool:
    """Turn the org's kill switch off. Returns whether it had been on.

    Cancelled work stays cancelled; resuming only allows new work again.
    """
    was_stopped = await is_org_stopped(db, org_id)
    await set_org_stopped(db, org_id, stopped=False, actor_id=actor_id)
    await record_audit(
        db,
        org_id=org_id,
        # No dedicated enum value: adding one is an ALTER TYPE that cannot be
        # reversed in downgrade(). The details say what happened.
        action=AuditAction.CONFIG_UPDATED,
        actor_id=actor_id,
        actor_type="user",
        resource_type="organization",
        resource_id=org_id,
        details={"action": "emergency_stop_resumed", "was_stopped": was_stopped},
        ip_address=ip_address,
    )
    await record_platform_audit(
        db,
        actor_user_id=actor_id,
        org_id=org_id,
        action="agents.emergency_stop_resumed",
        target_type="organization",
        target_id=org_id,
        metadata={"was_stopped": was_stopped},
        ip=ip_address,
    )
    await db.flush()
    return was_stopped
