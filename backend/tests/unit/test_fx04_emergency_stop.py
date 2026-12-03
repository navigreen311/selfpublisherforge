"""FX-04: the emergency stop must actually stop agent work.

Before FX-04 the stop only wrote CANCELLED onto rows: the simulated runner
slept through its remaining steps and then overwrote CANCELLED with
AWAITING_APPROVAL, the real executor overwrote it with COMPLETED/AWAITING,
queued Celery messages still ran, and new tasks could be created straight
after the stop. Every test here fails on main.

"Concurrent" stops are issued from a second session (``_stop_from_elsewhere``)
so the runner's own in-memory copy of the task still says RUNNING -- exactly
the situation a real stop from another request creates. The runner only
notices if it re-reads the database.
"""

from __future__ import annotations

import uuid
from types import SimpleNamespace
from typing import Any
from unittest.mock import AsyncMock, MagicMock, patch

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.agent_system import task_runner
from app.modules.agent_system.cancellation import (
    EmergencyStopActive,
    celery_task_id_for_task,
    is_org_stopped,
    transition_task,
)
from app.modules.agent_system.executor import TaskExecutor
from app.modules.agent_system.governance import emergency_stop, resume
from app.modules.agent_system.models import (
    Agent,
    AgentBudget,
    AgentTask,
    AgentType,
    AgentWorkflow,
    PermissionLevel,
    TaskPriority,
    TaskStatus,
    WorkflowStatus,
)
from app.modules.agent_system.schemas import TaskCreate, WorkflowCreate, WorkflowStepDefinition
from app.modules.agent_system.service import create_task, create_workflow
from app.modules.agent_system.workflow_engine import WorkflowEngine
from tests.conftest import TestingSessionLocal

OTHER_ORG = uuid.UUID("00000000-0000-0000-0000-0000000000b2")
_CALL_LLM = "app.modules.agent_system.executor._call_llm"
_LONG_TEXT = (
    "This is a thorough and well structured answer. It covers the topic in depth. "
    "Each sentence adds a new idea, with varied vocabulary and clear structure.\n\n"
) * 6


# ---------------------------------------------------------------------------
# Helpers / fixtures
# ---------------------------------------------------------------------------


async def _stop_from_elsewhere(org_id: uuid.UUID, actor_id: uuid.UUID) -> None:
    """Hit the emergency stop from a different session and commit it."""
    async with TestingSessionLocal() as other:
        await emergency_stop(other, org_id, actor_id=actor_id)
        await other.commit()


async def _db_status(db: AsyncSession, task_id: uuid.UUID) -> TaskStatus:
    result = await db.execute(select(AgentTask.status).where(AgentTask.id == task_id))
    return result.scalar_one()


async def _make_agent(
    db: AsyncSession, org_id: uuid.UUID, level: PermissionLevel = PermissionLevel.AUTO_EXECUTE_LOW
) -> Agent:
    agent = Agent(
        org_id=org_id,
        agent_type=AgentType.RESEARCH,
        name="FX-04 agent",
        permission_level=level,
        model_id="test-model",
        max_tokens=100,
        temperature=0.5,
        is_enabled=True,
        config={"quality_threshold": 0.0},
    )
    db.add(agent)
    await db.flush()
    db.add(AgentBudget(org_id=org_id, agent_id=agent.id, daily_token_limit=10**9, daily_usd_limit=10**6))
    await db.flush()
    return agent


async def _make_task(
    db: AsyncSession,
    org_id: uuid.UUID,
    agent: Agent,
    user_id: uuid.UUID,
    status: TaskStatus = TaskStatus.PENDING,
    celery_task_id: str | None = None,
) -> AgentTask:
    task = AgentTask(
        org_id=org_id,
        agent_id=agent.id,
        title="Research the market",
        status=status,
        created_by=user_id,
        input_data={"instructions": "go"},
        celery_task_id=celery_task_id,
    )
    db.add(task)
    await db.flush()
    await db.refresh(task)
    return task


@pytest.fixture
def fast_steps(monkeypatch: pytest.MonkeyPatch) -> list[int]:
    """Make the simulated runner instant; returns a list counting sleeps."""
    monkeypatch.setitem(
        task_runner.AGENT_STEPS,
        "research",
        [{"name": f"step {i}", "duration": 0.0} for i in range(4)],
    )
    calls: list[int] = []

    async def _sleep(_: float) -> None:
        calls.append(1)

    monkeypatch.setattr(task_runner, "asyncio", SimpleNamespace(sleep=_sleep))
    return calls


# ---------------------------------------------------------------------------
# Simulated runner (task_runner) -- the path HTTP actually uses
# ---------------------------------------------------------------------------


class TestTaskRunnerCooperativeCancel:
    async def test_stop_mid_run_ends_cancelled_and_stays_cancelled(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, monkeypatch: pytest.MonkeyPatch
    ):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id)
        await db.commit()

        monkeypatch.setitem(
            task_runner.AGENT_STEPS,
            "research",
            [{"name": f"step {i}", "duration": 0.0} for i in range(4)],
        )
        steps_run: list[int] = []

        async def _sleep(_: float) -> None:
            steps_run.append(1)
            if len(steps_run) == 2:  # stop arrives while step 2 is working
                await _stop_from_elsewhere(org_id, user_id)

        monkeypatch.setattr(task_runner, "asyncio", SimpleNamespace(sleep=_sleep))

        result = await task_runner.execute_task(db, task, agent)

        assert result["status"] == TaskStatus.CANCELLED.value
        assert len(steps_run) == 2, "runner kept working after the stop"
        assert await _db_status(db, task.id) == TaskStatus.CANCELLED
        await db.refresh(task)
        assert task.output_data is None
        assert task.error_message == "Emergency stop activated"

    async def test_runner_never_starts_a_cancelled_task(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, fast_steps: list[int]
    ):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id, status=TaskStatus.CANCELLED)
        await db.commit()

        result = await task_runner.execute_task(db, task, agent)

        assert result["status"] == TaskStatus.CANCELLED.value
        assert fast_steps == []
        assert await _db_status(db, task.id) == TaskStatus.CANCELLED

    async def test_runner_completes_when_not_stopped(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, fast_steps: list[int]
    ):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id)
        await db.commit()

        result = await task_runner.execute_task(db, task, agent)

        assert result["status"] == TaskStatus.AWAITING_APPROVAL.value
        assert len(fast_steps) == 4
        assert task.output_data is not None

    async def test_stream_ends_with_cancelled_event(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID, fast_steps: list[int]
    ):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id, status=TaskStatus.RUNNING)
        await db.commit()
        await _stop_from_elsewhere(org_id, user_id)

        events = [e async for e in task_runner.stream_task_execution(db, task.id)]

        assert '"cancelled"' in events[-1]
        assert not any('"completed"' in e for e in events)


# ---------------------------------------------------------------------------
# Real executor and workflow engine
# ---------------------------------------------------------------------------


class TestExecutorCooperativeCancel:
    async def test_stop_during_llm_call_never_becomes_completed(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id)
        await db.commit()

        async def _llm(*_a: Any, **_k: Any) -> dict[str, Any]:
            await _stop_from_elsewhere(org_id, user_id)
            return {"text": _LONG_TEXT, "tokens_used": 10, "cost_usd": 0.01, "model": "m"}

        with patch(_CALL_LLM, new=AsyncMock(side_effect=_llm)):
            result = await TaskExecutor(db).execute(task, user_role="admin")

        assert result.status == TaskStatus.CANCELLED
        assert await _db_status(db, task.id) == TaskStatus.CANCELLED
        assert result.output_data is None

    async def test_checkpoint_skips_llm_when_already_cancelled(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id, status=TaskStatus.CANCELLED)
        await db.commit()

        llm = AsyncMock()
        with patch(_CALL_LLM, new=llm):
            result = await TaskExecutor(db).execute(task, user_role="admin")

        llm.assert_not_called()
        assert result.status == TaskStatus.CANCELLED

    async def test_failure_does_not_overwrite_cancelled(self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id)
        await db.commit()

        async def _llm(*_a: Any, **_k: Any) -> dict[str, Any]:
            await _stop_from_elsewhere(org_id, user_id)
            raise RuntimeError("provider blew up")

        with patch(_CALL_LLM, new=AsyncMock(side_effect=_llm)):
            result = await TaskExecutor(db).execute(task, user_role="admin")

        assert result.status == TaskStatus.CANCELLED
        assert await _db_status(db, task.id) == TaskStatus.CANCELLED

    async def test_transition_cannot_leave_cancelled(self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID):
        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id, status=TaskStatus.CANCELLED)

        moved = await transition_task(
            db, task, TaskStatus.COMPLETED, from_statuses=(TaskStatus.CANCELLED, TaskStatus.RUNNING)
        )

        assert moved is False
        assert task.status == TaskStatus.CANCELLED


class TestWorkflowCooperativeCancel:
    async def test_stop_mid_workflow_cancels_and_skips_remaining_steps(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ):
        agent = await _make_agent(db, org_id)
        wf = await create_workflow(
            db,
            org_id,
            WorkflowCreate(
                name="two steps",
                steps=[
                    WorkflowStepDefinition(agent_id=agent.id, title="first"),
                    WorkflowStepDefinition(agent_id=agent.id, title="second"),
                ],
            ),
            created_by=user_id,
        )
        await db.commit()

        async def _llm(*_a: Any, **_k: Any) -> dict[str, Any]:
            await _stop_from_elsewhere(org_id, user_id)
            return {"text": _LONG_TEXT, "tokens_used": 10, "cost_usd": 0.01, "model": "m"}

        llm = AsyncMock(side_effect=_llm)
        with patch(_CALL_LLM, new=llm):
            result = await WorkflowEngine(db).start_workflow(wf, user_role="admin")

        assert result.status == WorkflowStatus.CANCELLED
        assert llm.await_count == 1, "the second step ran after the stop"
        tasks = (await db.execute(select(AgentTask).where(AgentTask.workflow_id == wf.id))).scalars().all()
        assert [t.status for t in tasks] == [TaskStatus.CANCELLED]

    async def test_stopped_org_workflow_does_not_start(self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID):
        agent = await _make_agent(db, org_id)
        wf = AgentWorkflow(
            org_id=org_id,
            name="wf",
            steps=[{"agent_id": str(agent.id), "title": "s", "status": "pending"}],
            created_by=user_id,
        )
        db.add(wf)
        await db.flush()
        await emergency_stop(db, org_id, actor_id=user_id)

        llm = AsyncMock()
        with patch(_CALL_LLM, new=llm):
            result = await WorkflowEngine(db).start_workflow(wf, user_role="admin")

        llm.assert_not_called()
        assert result.status == WorkflowStatus.CANCELLED


# ---------------------------------------------------------------------------
# Kill switch: revoke queued Celery work, refuse new work, resume, tenancy
# ---------------------------------------------------------------------------


class TestKillSwitch:
    async def test_revokes_queued_celery_messages_of_this_org_only(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ):
        mine_agent = await _make_agent(db, org_id)
        other_agent = await _make_agent(db, OTHER_ORG)
        queued = await _make_task(db, org_id, mine_agent, user_id, celery_task_id="agent-task-mine")
        theirs = await _make_task(db, OTHER_ORG, other_agent, user_id, celery_task_id="agent-task-theirs")

        with patch("app.tasks.agent_system.celery_app") as celery_app:
            await emergency_stop(db, org_id, actor_id=user_id)

        celery_app.control.revoke.assert_called_once_with(["agent-task-mine"], terminate=False)
        assert await _db_status(db, queued.id) == TaskStatus.CANCELLED
        assert await _db_status(db, theirs.id) == TaskStatus.PENDING

    async def test_broker_failure_does_not_fail_the_stop(self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID):
        agent = await _make_agent(db, org_id)
        queued = await _make_task(db, org_id, agent, user_id, celery_task_id="agent-task-x")

        with patch("app.tasks.agent_system.celery_app") as celery_app:
            celery_app.control.revoke.side_effect = ConnectionError("broker down")
            tasks_cancelled, _ = await emergency_stop(db, org_id, actor_id=user_id)

        assert tasks_cancelled == 1
        assert await _db_status(db, queued.id) == TaskStatus.CANCELLED
        assert await is_org_stopped(db, org_id)

    async def test_enqueue_records_celery_id_and_is_refused_while_stopped(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ):
        from app.tasks import agent_system as agent_tasks

        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id)

        with patch.object(agent_tasks.execute_agent_task, "apply_async", MagicMock()) as apply_async:
            celery_id = await agent_tasks.enqueue_agent_task(db, task, "writer")
            assert celery_id == celery_task_id_for_task(task.id)
            assert task.celery_task_id == celery_id
            apply_async.assert_called_once_with(args=[str(task.id), "writer"], task_id=celery_id)

            with patch("app.tasks.agent_system.celery_app") as celery_app:
                await emergency_stop(db, org_id, actor_id=user_id)
            celery_app.control.revoke.assert_called_once_with([celery_id], terminate=False)
            second = await _make_task(db, org_id, agent, user_id)
            with pytest.raises(EmergencyStopActive):
                await agent_tasks.enqueue_agent_task(db, second, "writer")
            assert apply_async.call_count == 1

    async def test_new_task_and_workflow_refused_while_stopped_until_resume(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ):
        agent = await _make_agent(db, org_id)
        payload = TaskCreate(agent_id=agent.id, title="after stop", priority=TaskPriority.MEDIUM)
        await emergency_stop(db, org_id, actor_id=user_id)

        with pytest.raises(EmergencyStopActive) as exc:
            await create_task(db, org_id, payload, created_by=user_id)
        assert exc.value.status_code == 409
        with pytest.raises(EmergencyStopActive):
            await create_workflow(
                db,
                org_id,
                WorkflowCreate(name="w", steps=[WorkflowStepDefinition(agent_id=agent.id, title="s")]),
                created_by=user_id,
            )

        assert await resume(db, org_id, actor_id=user_id) is True
        task = await create_task(db, org_id, payload, created_by=user_id)
        assert task.status == TaskStatus.PENDING
        assert not await is_org_stopped(db, org_id)

    async def test_other_org_unaffected(self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID):
        mine = await _make_agent(db, org_id)
        theirs_agent = await _make_agent(db, OTHER_ORG)
        my_task = await _make_task(db, org_id, mine, user_id, status=TaskStatus.RUNNING)
        their_task = await _make_task(db, OTHER_ORG, theirs_agent, user_id, status=TaskStatus.RUNNING)

        await emergency_stop(db, org_id, actor_id=user_id)

        assert await _db_status(db, my_task.id) == TaskStatus.CANCELLED
        assert await _db_status(db, their_task.id) == TaskStatus.RUNNING
        assert not await is_org_stopped(db, OTHER_ORG)
        created = await create_task(
            db, OTHER_ORG, TaskCreate(agent_id=theirs_agent.id, title="still fine"), created_by=user_id
        )
        assert created.status == TaskStatus.PENDING


class TestCeleryWorkerEntry:
    async def test_worker_cancels_instead_of_running_when_org_stopped(
        self, db: AsyncSession, org_id: uuid.UUID, user_id: uuid.UUID
    ):
        from app.tasks import agent_system as agent_tasks

        agent = await _make_agent(db, org_id)
        task = await _make_task(db, org_id, agent, user_id)
        await db.commit()
        # Kill switch on, but this task row slipped in as PENDING (e.g. a race).
        from app.modules.agent_system.cancellation import set_org_stopped

        await set_org_stopped(db, org_id, stopped=True, actor_id=user_id)
        await db.commit()

        llm = AsyncMock()
        with patch.object(agent_tasks, "async_session", TestingSessionLocal), patch(_CALL_LLM, new=llm):
            out = await agent_tasks._execute_agent_task_async(str(task.id), "admin")

        llm.assert_not_called()
        assert out["status"] == TaskStatus.CANCELLED.value
        assert await _db_status(db, task.id) == TaskStatus.CANCELLED
