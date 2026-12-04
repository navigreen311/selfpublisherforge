"""FastAPI router for the AI Agent System.

All endpoints under /api/v1/agents. The prefix is applied once, by main.py's
``include_router(..., prefix=f"{prefix}/agents")``; paths here must not repeat
it (they used to, which put half the API at /api/v1/agents/agents/...).

Roles (D-3, D-7): reads are open to every member of the org, viewer
included; creating, running, approving, rejecting, cancelling or stopping
agent *tasks* needs WRITE_ROLES; creating, configuring or deleting an *agent*
(D-7), budgets, and the emergency stop / resume need owner or admin.

Task runs go to the real executor through Celery (``runs.start_task_run``);
nothing here simulates work.
"""

from __future__ import annotations

from datetime import UTC, datetime
from decimal import Decimal
from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.responses import StreamingResponse

from app.core.audit import record_audit as record_platform_audit
from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.agent_system import runs, service
from app.modules.agent_system.audit import list_audit_entries, record_audit
from app.modules.agent_system.budgets import get_org_budget, set_org_budget, to_org_budget
from app.modules.agent_system.cancellation import ensure_org_not_stopped, get_org_control
from app.modules.agent_system.governance import (
    emergency_stop as gov_emergency_stop,
)
from app.modules.agent_system.governance import (
    resume as gov_resume,
)
from app.modules.agent_system.models import (
    AuditAction,
    TaskPriority,
    TaskStatus,
)
from app.modules.agent_system.schemas import (
    AgentConfigUpdate,
    AgentConfigureRequest,
    AgentListResponse,
    AgentResponse,
    AgentUsageResponse,
    AuditEntry,
    AuditListResponse,
    BudgetListResponse,
    BudgetStatus,
    BudgetUpdate,
    CustomAgentCreateRequest,
    EmergencyStopResponse,
    EmergencyStopStatusResponse,
    OrgBudgetResponse,
    OrgBudgetUpdate,
    TaskApproveRequest,
    TaskCancelRequest,
    TaskCreate,
    TaskCreateRequest,
    TaskExecutionResponse,
    TaskListResponse,
    TaskRateRequest,
    TaskRejectRequest,
    TaskResponse,
    WorkflowCreate,
    WorkflowListResponse,
    WorkflowResponse,
)

router = APIRouter()

# Roles that may create, run, change or cancel agent work (D-3). Module-local
# on purpose -- see PARALLEL_BUILD.md D-3. Viewers can read but not write.
WRITE_ROLES = ("owner", "admin", "editor", "writer")
# The kill switch and its resume are owner/admin only.
STOP_ROLES = ("owner", "admin")
# Creating, configuring and deleting agents is owner/admin only (D-7).
AGENT_ADMIN_ROLES = ("owner", "admin")


def _get_client_ip(request: Request) -> str | None:
    """Extract client IP from the request."""
    forwarded = request.headers.get("x-forwarded-for")
    if forwarded:
        return forwarded.split(",")[0].strip()
    if request.client:
        return request.client.host
    return None


def _compute_budget_pcts(budget) -> dict:
    """Compute percentage fields for a budget."""
    daily_token_pct = (
        (budget.tokens_used_today / budget.daily_token_limit * 100) if budget.daily_token_limit > 0 else 0.0
    )
    daily_usd_pct = (budget.usd_used_today / budget.daily_usd_limit * 100) if budget.daily_usd_limit > 0 else 0.0
    monthly_usd_pct = (
        (budget.usd_used_this_month / budget.monthly_usd_limit * 100) if budget.monthly_usd_limit > 0 else 0.0
    )
    return {
        "daily_token_pct": round(daily_token_pct, 2),
        "daily_usd_pct": round(daily_usd_pct, 2),
        "monthly_usd_pct": round(monthly_usd_pct, 2),
    }


# ---------------------------------------------------------------------------
# Agent endpoints
# ---------------------------------------------------------------------------


@router.get(
    "",
    response_model=AgentListResponse,
    summary="List agents",
    description="List available AI agent types for the organization.",
)
async def list_agents(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List available agent types for the organization."""
    agents = await service.list_agents(db, current_user["org_id"])
    return AgentListResponse(
        items=[AgentResponse.model_validate(a) for a in agents],
        total_count=len(agents),
    )


@router.get(
    "/{agent_id}/config",
    response_model=AgentResponse,
    summary="Get agent config",
    description="Get configuration details for a specific agent.",
)
async def get_agent_config(
    agent_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get agent configuration."""
    agent = await service.get_agent(db, agent_id, current_user["org_id"])
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    return AgentResponse.model_validate(agent)


@router.patch(
    "/{agent_id}/config",
    response_model=AgentResponse,
    summary="Update agent config",
    description="Update agent configuration including permissions, model, and budget. Requires admin or owner role.",
)
async def update_agent_config(
    agent_id: UUID,
    payload: AgentConfigUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*AGENT_ADMIN_ROLES)),
):
    """Update agent configuration (permissions, model, budget)."""
    agent = await service.update_agent_config(
        db,
        agent_id,
        current_user["org_id"],
        payload,
        actor_id=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")
    return AgentResponse.model_validate(agent)


# ---------------------------------------------------------------------------
# Task endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/tasks",
    response_model=TaskResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create agent task",
    description="Create a new task for an AI agent to execute.",
)
async def create_task(
    payload: TaskCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Create a new agent task."""
    # Verify agent exists
    agent = await service.get_agent(db, payload.agent_id, current_user["org_id"])
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    task = await service.create_task(
        db,
        current_user["org_id"],
        payload,
        created_by=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    return TaskResponse.model_validate(task)


@router.get(
    "/tasks",
    response_model=TaskListResponse,
    summary="List agent tasks",
    description="List tasks with optional filters by status, agent, and priority.",
)
async def list_tasks(
    status_filter: TaskStatus | None = Query(None, alias="status"),
    agent_id: UUID | None = Query(None),
    priority: TaskPriority | None = Query(None),
    cursor: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List tasks with optional filters."""
    tasks, next_cursor, has_more, total = await service.list_tasks(
        db,
        current_user["org_id"],
        status=status_filter,
        agent_id=agent_id,
        priority=priority,
        cursor=cursor,
        limit=limit,
    )
    return TaskListResponse(
        items=[TaskResponse.model_validate(t) for t in tasks],
        next_cursor=next_cursor,
        has_more=has_more,
        total_count=total,
    )


@router.get(
    "/tasks/{task_id}",
    response_model=TaskResponse,
    summary="Get task detail",
    description="Get task detail including input, output, and execution metadata.",
)
async def get_task(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get task detail with input/output."""
    task = await service.get_task(db, task_id, current_user["org_id"])
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return TaskResponse.model_validate(task)


@router.post(
    "/tasks/{task_id}/approve",
    response_model=TaskResponse,
    summary="Approve task output",
    description="Approve an agent task's output for use.",
)
async def approve_task(
    task_id: UUID,
    request: Request,
    payload: TaskApproveRequest | None = None,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Approve task output."""
    try:
        task = await service.approve_task(
            db,
            task_id,
            current_user["org_id"],
            approved_by=current_user["user_id"],
            payload=payload or TaskApproveRequest(),
            ip_address=_get_client_ip(request),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return TaskResponse.model_validate(task)


@router.post(
    "/tasks/{task_id}/reject",
    response_model=TaskResponse,
    summary="Reject task output",
    description="Reject a task's output and optionally request regeneration.",
)
async def reject_task(
    task_id: UUID,
    payload: TaskRejectRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Reject and optionally regenerate."""
    try:
        task = await service.reject_task(
            db,
            task_id,
            current_user["org_id"],
            rejected_by=current_user["user_id"],
            payload=payload,
            ip_address=_get_client_ip(request),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return TaskResponse.model_validate(task)


@router.post(
    "/tasks/{task_id}/cancel",
    response_model=TaskResponse,
    summary="Cancel task",
    description="Cancel a running or pending agent task.",
)
async def cancel_task(
    task_id: UUID,
    payload: TaskCancelRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Cancel running task."""
    try:
        task = await service.cancel_task(
            db,
            task_id,
            current_user["org_id"],
            cancelled_by=current_user["user_id"],
            reason=payload.reason,
            ip_address=_get_client_ip(request),
        )
    except ValueError as e:
        raise HTTPException(status_code=status.HTTP_400_BAD_REQUEST, detail=str(e)) from e

    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")
    return TaskResponse.model_validate(task)


# ---------------------------------------------------------------------------
# Workflow endpoints
# ---------------------------------------------------------------------------


@router.post(
    "/workflows",
    response_model=WorkflowResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create workflow",
    description="Create a multi-step agent workflow with dependent tasks.",
)
async def create_workflow(
    payload: WorkflowCreate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Create a multi-step workflow."""
    workflow = await service.create_workflow(
        db,
        current_user["org_id"],
        payload,
        created_by=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    return WorkflowResponse.model_validate(workflow)


@router.get(
    "/workflows",
    response_model=WorkflowListResponse,
    summary="List workflows",
    description="List agent workflows with pagination.",
)
async def list_workflows(
    cursor: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """List workflows."""
    workflows, next_cursor, has_more, total = await service.list_workflows(
        db,
        current_user["org_id"],
        cursor=cursor,
        limit=limit,
    )
    return WorkflowListResponse(
        items=[WorkflowResponse.model_validate(w) for w in workflows],
        next_cursor=next_cursor,
        has_more=has_more,
        total_count=total,
    )


@router.post(
    "/workflows/{workflow_id}/run",
    response_model=WorkflowResponse,
    summary="Run workflow",
    description=(
        "Start a draft workflow (or resume a paused one) on the real executor, through the "
        "agent task queue. Refused while the emergency stop is active."
    ),
)
async def run_workflow(
    workflow_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Enqueue a workflow for the worker (``agent_system.execute_workflow``)."""
    from app.modules.agent_system.models import WorkflowStatus
    from app.tasks.agent_system import AgentQueueUnavailable, enqueue_agent_workflow

    workflow = await service.get_workflow(db, workflow_id, current_user["org_id"])
    if workflow.status not in (WorkflowStatus.DRAFT, WorkflowStatus.PAUSED):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot run a workflow in status '{workflow.status.value}'.",
        )
    try:
        await enqueue_agent_workflow(db, workflow, user_role=current_user.get("role", "viewer"))
    except AgentQueueUnavailable:
        raise runs.AgentQueueUnavailableError() from None
    await db.refresh(workflow)
    return WorkflowResponse.model_validate(workflow)


# ---------------------------------------------------------------------------
# Budget endpoints
# ---------------------------------------------------------------------------


@router.get(
    "/budgets",
    response_model=BudgetListResponse,
    summary="Get agent budgets",
    description="Get budget status (token/USD limits and usage) for all agents.",
)
async def get_budgets(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get budget status (token/USD/daily) for all agents."""
    budgets = await service.get_budgets(db, current_user["org_id"])
    items = []
    for b in budgets:
        pcts = _compute_budget_pcts(b)
        item = BudgetStatus.model_validate(b)
        item.daily_token_pct = pcts["daily_token_pct"]
        item.daily_usd_pct = pcts["daily_usd_pct"]
        item.monthly_usd_pct = pcts["monthly_usd_pct"]
        items.append(item)
    return BudgetListResponse(items=items)


@router.patch(
    "/budgets",
    response_model=BudgetStatus,
    summary="Update agent budget",
    description="Update budget limits for a specific agent. Requires admin or owner role.",
)
async def update_budgets(
    payload: BudgetUpdate,
    request: Request,
    agent_id: UUID = Query(...),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*AGENT_ADMIN_ROLES)),
):
    """Update budget limits for a specific agent."""
    budget = await service.update_budget(
        db,
        current_user["org_id"],
        agent_id,
        payload,
        actor_id=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    if budget is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Budget not found")

    result = BudgetStatus.model_validate(budget)
    pcts = _compute_budget_pcts(budget)
    result.daily_token_pct = pcts["daily_token_pct"]
    result.daily_usd_pct = pcts["daily_usd_pct"]
    result.monthly_usd_pct = pcts["monthly_usd_pct"]
    return result


def _org_budget_response(org_id: UUID, row) -> OrgBudgetResponse:  # type: ignore[no-untyped-def]
    if row is None:
        return OrgBudgetResponse(org_id=org_id)
    view = to_org_budget(row)
    return OrgBudgetResponse(
        org_id=org_id,
        monthly_usd_limit=float(row.monthly_usd_limit) if row.monthly_usd_limit is not None else None,
        per_task_usd_limit=float(row.per_task_usd_limit) if row.per_task_usd_limit is not None else None,
        spent_usd_this_month=view.spent_usd,
        period_start=view.period_start.date(),
    )


@router.get(
    "/budgets/org",
    response_model=OrgBudgetResponse,
    summary="Get the organization's agent budget",
    description="Org-wide monthly and per-task USD limits for agent work, and this month's spend.",
)
async def get_org_agent_budget(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Read the org's persisted agent budget (null limits = none set)."""
    row = await get_org_budget(db, current_user["org_id"])
    return _org_budget_response(current_user["org_id"], row)


@router.put(
    "/budgets/org",
    response_model=OrgBudgetResponse,
    summary="Set the organization's agent budget",
    description="Set org-wide monthly and per-task USD limits (null = no limit). Requires admin or owner role.",
)
async def put_org_agent_budget(
    payload: OrgBudgetUpdate,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*AGENT_ADMIN_ROLES)),
):
    """Persist the org's agent budget; audited."""
    row = await set_org_budget(
        db,
        current_user["org_id"],
        monthly_usd_limit=payload.monthly_usd_limit,
        per_task_usd_limit=payload.per_task_usd_limit,
        actor_id=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    await db.commit()
    return _org_budget_response(current_user["org_id"], row)


# ---------------------------------------------------------------------------
# Emergency stop
# ---------------------------------------------------------------------------


@router.post(
    "/emergency-stop",
    response_model=EmergencyStopResponse,
    summary="Emergency stop all agents",
    description="Immediately cancel all running tasks and workflows. Requires admin or owner role.",
)
async def emergency_stop(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*STOP_ROLES)),
):
    """Emergency stop all running tasks and workflows."""
    tasks_cancelled, workflows_cancelled = await gov_emergency_stop(
        db,
        current_user["org_id"],
        actor_id=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    return EmergencyStopResponse(
        tasks_cancelled=tasks_cancelled,
        workflows_cancelled=workflows_cancelled,
        message=(
            f"Emergency stop complete. {tasks_cancelled} tasks and {workflows_cancelled} workflows cancelled. "
            "New agent work is refused until an owner or admin resumes."
        ),
        emergency_stop_active=True,
    )


@router.get(
    "/emergency-stop",
    response_model=EmergencyStopStatusResponse,
    summary="Emergency stop status",
    description="Whether the agent emergency stop is active for the organization.",
)
async def emergency_stop_status(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Report the org's kill-switch state."""
    control = await get_org_control(db, current_user["org_id"])
    if control is None:
        return EmergencyStopStatusResponse(emergency_stop_active=False)
    return EmergencyStopStatusResponse(
        emergency_stop_active=control.emergency_stop_active,
        stopped_at=control.stopped_at,
        resumed_at=control.resumed_at,
    )


@router.post(
    "/emergency-stop/resume",
    response_model=EmergencyStopStatusResponse,
    summary="Resume agents after an emergency stop",
    description=(
        "Clear the emergency stop so new agent work can be created again. Cancelled work stays "
        "cancelled. Requires admin or owner role."
    ),
)
async def emergency_stop_resume(
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*STOP_ROLES)),
):
    """Turn the org's kill switch off."""
    was_stopped = await gov_resume(
        db,
        current_user["org_id"],
        actor_id=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    control = await get_org_control(db, current_user["org_id"])
    return EmergencyStopStatusResponse(
        emergency_stop_active=False,
        stopped_at=control.stopped_at if control else None,
        resumed_at=control.resumed_at if control else None,
        message="Agents resumed." if was_stopped else "Emergency stop was not active.",
    )


# ---------------------------------------------------------------------------
# Audit trail
# ---------------------------------------------------------------------------


@router.get(
    "/audit",
    response_model=AuditListResponse,
    summary="Get audit trail",
    description="Get paginated audit trail of agent actions with optional filters.",
)
async def get_audit_trail(
    action: AuditAction | None = Query(None),
    actor_id: UUID | None = Query(None),
    resource_type: str | None = Query(None),
    resource_id: UUID | None = Query(None),
    cursor: str | None = Query(None),
    limit: int = Query(20, ge=1, le=100),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get paginated audit trail."""
    entries, next_cursor, has_more, total = await list_audit_entries(
        db,
        org_id=current_user["org_id"],
        action=action,
        actor_id=actor_id,
        resource_type=resource_type,
        resource_id=resource_id,
        cursor=cursor,
        limit=limit,
    )
    return AuditListResponse(
        items=[AuditEntry.model_validate(e) for e in entries],
        next_cursor=next_cursor,
        has_more=has_more,
        total_count=total,
    )


# ---------------------------------------------------------------------------
# Extended task execution endpoints (Worker 02)
# ---------------------------------------------------------------------------


@router.post(
    "/{agent_id}/tasks",
    response_model=TaskExecutionResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create and run a task",
    description="Create a new task for a specific agent and begin execution.",
)
async def create_agent_task(
    agent_id: UUID,
    payload: TaskCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Create a task for a specific agent and hand it to the real executor."""
    if payload.agent_id is not None and payload.agent_id != agent_id:
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Body agent_id does not match the agent in the URL",
        )

    # Verify agent exists
    agent = await service.get_agent(db, agent_id, current_user["org_id"])
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    # Create the task
    task_create = TaskCreate(
        agent_id=agent_id,
        title=payload.task_type,
        description=payload.instructions,
        priority=TaskPriority.MEDIUM if payload.priority == "normal" else TaskPriority.HIGH,
        input_data={
            "task_type": payload.task_type,
            "book_id": str(payload.book_id) if payload.book_id else None,
            "instructions": payload.instructions,
            "execution_mode": payload.execution_mode,
            "max_tokens": payload.max_tokens,
        },
    )

    task = await service.create_task(
        db,
        current_user["org_id"],
        task_create,
        created_by=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )

    # Enqueue for the real executor (Celery); the response reports the row.
    task = await runs.start_task_run(db, task, user_role=current_user.get("role", "viewer"))
    return TaskExecutionResponse(**runs.execution_payload(task))


@router.post(
    "/tasks/{task_id}/regenerate",
    response_model=TaskExecutionResponse,
    summary="Regenerate task output",
    description="Re-run a task to generate new output.",
)
async def regenerate_task(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Regenerate task output: run the task again on the real executor."""
    task = await service.get_task(db, task_id, current_user["org_id"])
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    agent = await service.get_agent(db, task.agent_id, current_user["org_id"])
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    await ensure_org_not_stopped(db, current_user["org_id"])
    if task.status in (TaskStatus.CANCELLED, TaskStatus.RUNNING):
        raise HTTPException(
            status_code=status.HTTP_409_CONFLICT,
            detail=f"Cannot regenerate a task in status '{task.status.value}'; create a new task instead.",
        )

    # Reset the run fields and re-enqueue. Spend already recorded stays recorded.
    task.status = TaskStatus.PENDING
    task.output_data = None
    task.error_message = None
    task.tokens_used = 0
    task.cost_usd = Decimal("0")
    task.quality_score = None
    task.started_at = None
    task.completed_at = None
    await db.commit()

    task = await runs.start_task_run(db, task, user_role=current_user.get("role", "viewer"))
    return TaskExecutionResponse(**runs.execution_payload(task))


@router.post(
    "/tasks/{task_id}/rate",
    response_model=TaskResponse,
    summary="Rate task output",
    description="Rate the quality of a task's output (1-5 stars).",
)
async def rate_task(
    task_id: UUID,
    payload: TaskRateRequest,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Rate task output quality."""
    task = await service.get_task(db, task_id, current_user["org_id"])
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    task.quality_score = float(payload.rating)
    await db.commit()
    await db.refresh(task)

    return TaskResponse.model_validate(task)


@router.post(
    "/tasks/{task_id}/stop",
    response_model=TaskResponse,
    summary="Stop running task",
    description="Stop a currently running task.",
)
async def stop_running_task(
    task_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Stop a running task (and revoke its queued Celery message)."""
    task = await runs.stop_task(
        db,
        task_id,
        current_user["org_id"],
        actor_id=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    return TaskResponse.model_validate(task)


@router.get(
    "/tasks/{task_id}/stream",
    summary="Stream task execution",
    description="Server-Sent Events stream of task execution progress.",
)
async def stream_task(
    task_id: UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Stream the task's real progress (read from its row) via SSE."""
    # Verify task exists
    task = await service.get_task(db, task_id, current_user["org_id"])
    if task is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Task not found")

    return StreamingResponse(
        runs.stream_task_progress(db, task_id, current_user["org_id"]),
        media_type="text/event-stream",
    )


@router.get(
    "/usage",
    response_model=AgentUsageResponse,
    summary="Get usage statistics",
    description="Get agent usage stats including tasks, tokens, and costs.",
)
async def get_agent_usage(
    period: str = Query("30d", description="Time period (e.g., 7d, 30d, 90d)"),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
):
    """Get usage statistics for agents."""
    from sqlalchemy import func, select

    from app.modules.agent_system.models import Agent, AgentTask

    # Parse period to days
    days = 30
    if period.endswith("d"):
        days = int(period[:-1])

    # Calculate date threshold
    from datetime import timedelta

    threshold = datetime.now(UTC) - timedelta(days=days)

    # Total tasks
    total_result = await db.execute(
        select(func.count(AgentTask.id)).where(
            AgentTask.org_id == current_user["org_id"],
            AgentTask.created_at >= threshold,
        )
    )
    total_tasks = total_result.scalar_one()

    # Running tasks
    running_result = await db.execute(
        select(func.count(AgentTask.id)).where(
            AgentTask.org_id == current_user["org_id"],
            AgentTask.status == TaskStatus.RUNNING,
        )
    )
    running_tasks = running_result.scalar_one()

    # Total tokens and cost
    usage_result = await db.execute(
        select(
            func.sum(AgentTask.tokens_used),
            func.sum(AgentTask.cost_usd),
        ).where(
            AgentTask.org_id == current_user["org_id"],
            AgentTask.created_at >= threshold,
        )
    )
    total_tokens, total_cost = usage_result.one()
    total_tokens = total_tokens or 0
    total_cost = total_cost or 0.0

    # By agent
    by_agent_result = await db.execute(
        select(
            Agent.name,
            Agent.id,
            func.count(AgentTask.id).label("task_count"),
            func.sum(AgentTask.tokens_used).label("tokens"),
            func.sum(AgentTask.cost_usd).label("cost"),
        )
        .join(AgentTask, Agent.id == AgentTask.agent_id)
        .where(
            AgentTask.org_id == current_user["org_id"],
            AgentTask.created_at >= threshold,
        )
        .group_by(Agent.id, Agent.name)
    )

    by_agent = [
        {
            "agent_name": row.name,
            "agent_id": str(row.id),
            "tasks": row.task_count,
            "tokens": row.tokens or 0,
            "cost": row.cost or 0.0,
        }
        for row in by_agent_result
    ]

    return AgentUsageResponse(
        total_tasks=total_tasks,
        running_tasks=running_tasks,
        total_tokens=total_tokens,
        total_cost=total_cost,
        by_agent=by_agent,
    )


@router.patch(
    "/{agent_id}",
    response_model=AgentResponse,
    summary="Configure agent",
    description="Update agent configuration and settings. Requires owner or admin role (D-7).",
)
async def configure_agent(
    agent_id: UUID,
    payload: AgentConfigureRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*AGENT_ADMIN_ROLES)),
):
    """Configure agent settings."""
    # Map AgentConfigureRequest to AgentConfigUpdate -- only the fields the
    # caller actually sent. (Passing every field explicitly made them all
    # "set", so a PATCH of just the name wrote NULL into model_id & co.)
    sent = payload.model_dump(exclude_unset=True)
    column_fields = {
        "name": "name",
        "description": "description",
        "system_prompt": "system_prompt",
        "model": "model_id",
        "max_tokens": "max_tokens",
        "temperature": "temperature",
    }
    update_fields: dict = {column_fields[k]: v for k, v in sent.items() if k in column_fields}
    config_fields = {k: v for k, v in sent.items() if k not in column_fields}
    if config_fields:
        existing = await service.get_agent(db, agent_id, current_user["org_id"])
        # Merge, so keys such as is_custom survive a settings change.
        update_fields["config"] = {**(existing.config or {}), **config_fields}
    config_update = AgentConfigUpdate(**update_fields)

    agent = await service.update_agent_config(
        db,
        agent_id,
        current_user["org_id"],
        config_update,
        actor_id=current_user["user_id"],
        ip_address=_get_client_ip(request),
    )
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    return AgentResponse.model_validate(agent)


@router.post(
    "",
    response_model=AgentResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create custom agent",
    description="Create a new custom agent with specific capabilities. Requires owner or admin role (D-7).",
)
async def create_custom_agent(
    payload: CustomAgentCreateRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*AGENT_ADMIN_ROLES)),
):
    """Create a custom agent."""
    from app.modules.agent_system.models import Agent, AgentType

    # Create agent
    agent = Agent(
        org_id=current_user["org_id"],
        agent_type=AgentType.RESEARCH,  # Default to research type for custom agents
        name=payload.name,
        description=payload.description,
        system_prompt=payload.system_prompt,
        model_id=payload.model,
        max_tokens=payload.max_tokens,
        temperature=payload.temperature,
        config={
            "category": payload.category,
            "icon": payload.icon,
            "task_types": payload.task_types,
            "default_execution_mode": payload.default_execution_mode,
            "is_custom": True,
        },
    )

    db.add(agent)
    await db.commit()
    await db.refresh(agent)

    # Record audit
    await record_audit(
        db,
        org_id=current_user["org_id"],
        action=AuditAction.CONFIG_UPDATED,
        actor_id=current_user["user_id"],
        actor_type="user",
        resource_type="agent",
        resource_id=agent.id,
        details={"action": "created_custom_agent", "name": payload.name},
        ip_address=_get_client_ip(request),
    )
    await record_platform_audit(
        db,
        actor_user_id=current_user["user_id"],
        org_id=current_user["org_id"],
        action="agents.agent_created",
        target_type="agent",
        target_id=agent.id,
        metadata={"name": payload.name},
        ip=_get_client_ip(request),
    )
    await db.commit()

    return AgentResponse.model_validate(agent)


@router.delete(
    "/{agent_id}",
    status_code=status.HTTP_204_NO_CONTENT,
    summary="Delete custom agent",
    description="Delete a custom agent (soft delete). Requires owner or admin role (D-7).",
)
async def delete_custom_agent(
    agent_id: UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*AGENT_ADMIN_ROLES)),
):
    """Delete a custom agent."""
    agent = await service.get_agent(db, agent_id, current_user["org_id"])
    if agent is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Agent not found")

    # Only allow deletion of custom agents
    if not agent.config or not agent.config.get("is_custom"):
        raise HTTPException(
            status_code=status.HTTP_400_BAD_REQUEST,
            detail="Cannot delete default agents",
        )

    # Soft delete
    agent.deleted_at = datetime.now(UTC)
    await db.commit()

    # Record audit
    await record_audit(
        db,
        org_id=current_user["org_id"],
        action=AuditAction.CONFIG_UPDATED,
        actor_id=current_user["user_id"],
        actor_type="user",
        resource_type="agent",
        resource_id=agent.id,
        details={"action": "deleted_custom_agent", "name": agent.name},
        ip_address=_get_client_ip(request),
    )
    await record_platform_audit(
        db,
        actor_user_id=current_user["user_id"],
        org_id=current_user["org_id"],
        action="agents.agent_deleted",
        target_type="agent",
        target_id=agent.id,
        metadata={"name": agent.name},
        ip=_get_client_ip(request),
    )
    await db.commit()
