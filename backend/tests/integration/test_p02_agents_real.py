"""P-02: agents run on the real executor; persisted budgets; owner/admin agent config.

Every test here fails on main (da8ab1f), where the HTTP run routes called a
simulated runner (sleeps, canned text, fixed cost), org budgets lived in a
dict per CostTracker instance, any writer could create/configure/delete an
agent, and the executor never consulted the knowledge vault.

No test makes a network call: the LLM provider is a fake registered in place
of the factory's providers, the knowledge vault search is replaced, and the
Celery broker is either eager (``celery_eager``) or a recorder.
"""

from __future__ import annotations

import logging
import uuid
from collections.abc import AsyncIterator
from decimal import Decimal
from typing import Any

import pytest
from httpx import ASGITransport, AsyncClient
from kombu.exceptions import OperationalError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.dependencies import get_current_user
from app.core.tenant import tenant_bypass, tenant_context
from app.database import get_db
from app.main import create_app
from app.models.platform import PlatformAuditLog, PlatformEvent
from app.modules.agent_system import executor as executor_module
from app.modules.agent_system import knowledge_context
from app.modules.agent_system.budgets import DbBudgetStore
from app.modules.agent_system.cancellation import celery_task_id_for_task, celery_task_id_for_workflow
from app.modules.agent_system.governance import emergency_stop
from app.modules.agent_system.models import (
    Agent,
    AgentOrgBudget,
    AgentTask,
    AgentType,
    AgentWorkflow,
    PermissionLevel,
    TaskStatus,
    WorkflowStatus,
)
from app.modules.agent_system.templates import get_template, list_templates
from app.modules.llm_orchestration.cost_tracker import CostTracker
from app.modules.llm_orchestration.providers.base import BaseLLMProvider, LLMRequest, LLMResponse, LLMStreamChunk
from app.modules.llm_orchestration.router_config import ProviderName
from app.tasks import agent_system as agent_tasks
from tests.conftest import TestingSessionLocal
from tests.tenant_helpers import as_tenant_user

API = "/api/v1/agents"
FAKE_TEXT = (
    "Romance readers in the cozy fantasy niche reward series with a found-family cast. "
    "Competitor blurbs lean on comfort, low stakes, and a strong sense of place. "
    "Keyword gaps exist around 'cottagecore mystery' and 'witchy bakery romance'."
)


# ---------------------------------------------------------------------------
# Fakes and fixtures
# ---------------------------------------------------------------------------


class FakeProvider(BaseLLMProvider):
    """An LLM provider that answers from memory and records every request."""

    def __init__(self, text: str = FAKE_TEXT, input_tokens: int = 1200, output_tokens: int = 800, on_generate=None):
        self.text = text
        self.input_tokens = input_tokens
        self.output_tokens = output_tokens
        self.requests: list[LLMRequest] = []
        self.on_generate = on_generate

    @property
    def provider_name(self) -> str:
        return "anthropic"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        self.requests.append(request)
        if self.on_generate is not None:
            await self.on_generate(request)
        return LLMResponse(
            model_id=request.model_id,
            content=self.text,
            input_tokens=self.input_tokens,
            output_tokens=self.output_tokens,
            total_tokens=self.input_tokens + self.output_tokens,
            finish_reason="end_turn",
        )

    async def generate_stream(self, request: LLMRequest) -> AsyncIterator[LLMStreamChunk]:  # pragma: no cover
        raise NotImplementedError
        yield

    async def health_check(self) -> bool:  # pragma: no cover
        return True


@pytest.fixture(autouse=True)
def no_redis_cost_reporting(monkeypatch: pytest.MonkeyPatch) -> None:
    """The cost tracker's Redis reporting is not under test (and a refused
    localhost connect costs ~2 s on Windows). Budgets are in the database."""

    async def _skip(self, **_kwargs):
        return None

    monkeypatch.setattr(CostTracker, "_persist_to_redis", _skip)


@pytest.fixture
def fake_provider(monkeypatch: pytest.MonkeyPatch) -> FakeProvider:
    provider = FakeProvider()
    monkeypatch.setattr(executor_module, "build_default_providers", lambda *a, **k: {ProviderName.ANTHROPIC: provider})
    return provider


@pytest.fixture
def vault(monkeypatch: pytest.MonkeyPatch) -> dict[str, Any]:
    """The knowledge vault search; returns ``state["hits"]`` or raises ``state["error"]``."""
    state: dict[str, Any] = {"hits": [], "error": None, "calls": []}

    async def fake_search(db, org_id, query, limit):
        state["calls"].append({"org_id": org_id, "query": query, "limit": limit})
        if state["error"] is not None:
            raise state["error"]
        return state["hits"]

    monkeypatch.setattr(knowledge_context, "search_vault", fake_search)
    return state


@pytest.fixture
def worker_sessions(monkeypatch: pytest.MonkeyPatch) -> None:
    """The Celery task bodies open their sessions on the test database."""
    monkeypatch.setattr(agent_tasks, "async_session", TestingSessionLocal)


@pytest.fixture
def revoked(monkeypatch: pytest.MonkeyPatch) -> list[list[str]]:
    calls: list[list[str]] = []
    monkeypatch.setattr(agent_tasks, "revoke_celery_tasks", lambda ids: calls.append(list(ids)))
    return calls


@pytest.fixture
def broker(monkeypatch: pytest.MonkeyPatch) -> list[dict[str, Any]]:
    """A broker that records messages instead of running them."""
    sent: list[dict[str, Any]] = []

    def apply_async(args=None, kwargs=None, task_id=None, **_options):
        sent.append({"args": list(args or []), "task_id": task_id})

    monkeypatch.setattr(agent_tasks.execute_agent_task, "apply_async", apply_async)
    return sent


def _client(db: AsyncSession, tenant, role: str) -> AsyncClient:
    app = create_app()

    async def override_get_db():
        yield db
        await db.commit()

    app.dependency_overrides[get_db] = override_get_db
    app.dependency_overrides[get_current_user] = as_tenant_user(
        {"user_id": tenant.user_id, "org_id": tenant.org_id, "role": role}
    )
    return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")


async def _agent(db: AsyncSession, org_id: uuid.UUID, **overrides: Any) -> Agent:
    values: dict[str, Any] = {
        "org_id": org_id,
        "agent_type": AgentType.RESEARCH,
        "name": "P-02 research agent",
        "permission_level": PermissionLevel.DRAFT_ONLY,
        "max_tokens": 1000,
        "temperature": 0.3,
        "system_prompt": "You research book markets.",
        "config": {"is_custom": True},
    }
    values.update(overrides)
    agent = Agent(**values)
    db.add(agent)
    await db.commit()
    await db.refresh(agent)
    return agent


async def _task_row(db: AsyncSession, task_id: str | uuid.UUID) -> AgentTask:
    with tenant_bypass("test: read a task row by id (agent_tasks is a tenant table, Q-01)"):
        result = await db.execute(
            select(AgentTask).where(AgentTask.id == uuid.UUID(str(task_id))).execution_options(populate_existing=True)
        )
    return result.scalar_one()


def _run_body(task_type: str = "research", instructions: str = "Find gaps in cozy fantasy") -> dict[str, str]:
    return {"task_type": task_type, "instructions": instructions}


# ---------------------------------------------------------------------------
# T-008: HTTP run routes go to the real executor through Celery
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("celery_eager", "worker_sessions", "vault")
class TestRealExecutorOverHttp:
    async def test_create_enqueues_and_records_real_output_and_cost(
        self, db_session: AsyncSession, org_a, fake_provider: FakeProvider
    ):
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "writer") as c:
            resp = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert resp.status_code == 201, resp.text
        body = resp.json()

        # The fake provider was really called, with the agent's own model first.
        assert len(fake_provider.requests) == 1
        request = fake_provider.requests[0]
        assert request.model_id == get_settings().DEFAULT_LLM_MODEL
        assert "Find gaps in cozy fantasy" in request.prompt
        assert request.system_prompt == "You research book markets."

        expected_cost = CostTracker().calculate_cost(request.model_id, 1200, 800)
        assert expected_cost > 0

        task = await _task_row(db_session, body["task_id"])
        assert task.celery_task_id == celery_task_id_for_task(task.id)
        assert task.status == TaskStatus.AWAITING_APPROVAL  # draft-only agent
        assert task.output_data["text"] == FAKE_TEXT
        assert task.tokens_used == 2000
        assert task.cost_usd == Decimal(str(expected_cost))

        assert body["status"] == "awaiting_approval"
        assert body["output"] == FAKE_TEXT
        assert body["tokens_used"] == 2000
        assert body["cost"] == pytest.approx(expected_cost)
        assert body["progress"] == 100

        # Spend landed in the persisted org budget, and the event was emitted.
        with tenant_context(org_a.org_id):
            spend = (
                await db_session.execute(select(AgentOrgBudget).where(AgentOrgBudget.org_id == org_a.org_id))
            ).scalar_one()
        assert spend.spent_usd_this_month == Decimal(str(expected_cost))
        events = (
            (await db_session.execute(select(PlatformEvent).where(PlatformEvent.org_id == org_a.org_id)))
            .scalars()
            .all()
        )
        completed = [e for e in events if e.event_type == "agent.task.completed"]
        assert len(completed) == 1
        assert completed[0].payload["task_id"] == str(task.id)
        assert FAKE_TEXT not in str(completed[0].payload)  # ids and figures only

    async def test_regenerate_runs_again_on_the_real_executor(
        self, db_session: AsyncSession, org_a, fake_provider: FakeProvider
    ):
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "editor") as c:
            first = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
            fake_provider.text = FAKE_TEXT + " Second take."
            again = await c.post(f"{API}/tasks/{first.json()['task_id']}/regenerate")
        assert again.status_code == 200, again.text
        assert again.json()["output"] == FAKE_TEXT + " Second take."
        assert len(fake_provider.requests) == 2

    async def test_no_configured_provider_fails_the_task_instead_of_faking_output(
        self, db_session: AsyncSession, org_a, monkeypatch: pytest.MonkeyPatch
    ):
        monkeypatch.setattr(executor_module, "build_default_providers", lambda *a, **k: {})
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "writer") as c:
            resp = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert resp.status_code == 201, resp.text
        assert resp.json()["status"] == "failed"
        assert resp.json()["output"] is None
        task = await _task_row(db_session, resp.json()["task_id"])
        assert "not configured" in (task.error_message or "")
        assert task.cost_usd == 0
        events = (await db_session.execute(select(PlatformEvent.event_type))).scalars().all()
        assert "agent.task.failed" in events

    async def test_stream_reports_the_rows_real_output(self, db_session: AsyncSession, org_a):
        agent = await _agent(db_session, org_a.org_id)
        task = AgentTask(
            org_id=org_a.org_id,
            agent_id=agent.id,
            title="t",
            status=TaskStatus.AWAITING_APPROVAL,
            output_data={"text": "the real stored output"},
            created_by=org_a.user_id,
        )
        failed = AgentTask(
            org_id=org_a.org_id,
            agent_id=agent.id,
            title="f",
            status=TaskStatus.FAILED,
            error_message="Budget exceeded: nope",
            created_by=org_a.user_id,
        )
        db_session.add_all([task, failed])
        await db_session.commit()
        async with _client(db_session, org_a, "viewer") as c:
            ok = await c.get(f"{API}/tasks/{task.id}/stream")
            bad = await c.get(f"{API}/tasks/{failed.id}/stream")
        assert ok.status_code == 200
        assert '"completed"' in ok.text
        assert "the real stored output" in ok.text
        assert "Market Research Report" not in ok.text  # the simulated runner's canned text
        assert '"failed"' in bad.text
        assert "Budget exceeded" in bad.text


@pytest.mark.usefixtures("worker_sessions", "vault")
class TestQueueAndKillSwitch:
    async def test_emergency_stop_revokes_the_stored_id_and_the_task_ends_cancelled(
        self,
        db_session: AsyncSession,
        org_a,
        fake_provider: FakeProvider,
        broker: list[dict[str, Any]],
        revoked: list[list[str]],
    ):
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "writer") as c:
            resp = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert resp.status_code == 201, resp.text
        assert resp.json()["status"] == "pending"
        task_id = resp.json()["task_id"]
        stored = celery_task_id_for_task(task_id)
        assert broker == [{"args": [task_id, "writer"], "task_id": stored}]
        assert (await _task_row(db_session, task_id)).celery_task_id == stored

        async with _client(db_session, org_a, "admin") as c:
            stop = await c.post(f"{API}/emergency-stop")
        assert stop.status_code == 200, stop.text
        assert revoked == [[stored]]

        # The broker delivers the message anyway (a revoke can lose the race):
        # the worker finds the row cancelled and never calls the LLM.
        with tenant_context(org_a.org_id):  # as OrgScopedTask runs it
            await agent_tasks._execute_agent_task_async(task_id, "writer", str(org_a.org_id))
        assert (await _task_row(db_session, task_id)).status == TaskStatus.CANCELLED
        assert fake_provider.requests == []

    async def test_stop_during_the_llm_call_ends_cancelled(
        self, db_session: AsyncSession, org_a, monkeypatch: pytest.MonkeyPatch, revoked: list[list[str]]
    ):
        agent = await _agent(db_session, org_a.org_id)
        task = AgentTask(
            org_id=org_a.org_id,
            agent_id=agent.id,
            title="mid-run stop",
            created_by=org_a.user_id,
            celery_task_id="agent-task-mid-run",
        )
        db_session.add(task)
        await db_session.commit()

        async def stop_while_generating(_request: LLMRequest) -> None:
            await emergency_stop(db_session, org_a.org_id, actor_id=org_a.user_id)

        provider = FakeProvider(on_generate=stop_while_generating)
        result = await executor_module.TaskExecutor(db_session, providers={ProviderName.ANTHROPIC: provider}).execute(
            task, user_role="writer"
        )
        await db_session.commit()

        assert len(provider.requests) == 1
        assert result.status == TaskStatus.CANCELLED
        assert result.output_data is None
        assert revoked == [["agent-task-mid-run"]]

    async def test_stop_endpoint_revokes_the_tasks_message(
        self, db_session: AsyncSession, org_a, broker: list[dict[str, Any]], revoked: list[list[str]]
    ):
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "writer") as c:
            created = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
            stopped = await c.post(f"{API}/tasks/{created.json()['task_id']}/stop")
        assert stopped.status_code == 200, stopped.text
        assert stopped.json()["status"] == "cancelled"
        assert revoked == [[celery_task_id_for_task(created.json()["task_id"])]]

    async def test_broker_down_is_a_503_and_the_task_is_failed_not_left_pending(
        self, db_session: AsyncSession, org_a, monkeypatch: pytest.MonkeyPatch
    ):
        def refuse(*_a, **_k):
            raise OperationalError("broker unreachable")

        monkeypatch.setattr(agent_tasks.execute_agent_task, "apply_async", refuse)
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "writer") as c:
            resp = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert resp.status_code == 503, resp.text
        with tenant_bypass("test: every task row (agent_tasks is a tenant table, Q-01)"):
            tasks = (await db_session.execute(select(AgentTask))).scalars().all()
        assert [t.status for t in tasks] == [TaskStatus.FAILED]


@pytest.mark.usefixtures("worker_sessions")
class TestWorkflowRun:
    async def test_run_enqueues_the_workflow_under_its_stored_id(
        self, db_session: AsyncSession, org_a, org_b, monkeypatch: pytest.MonkeyPatch
    ):
        sent: list[dict[str, Any]] = []
        monkeypatch.setattr(
            agent_tasks.execute_agent_workflow,
            "apply_async",
            lambda args=None, task_id=None, **_k: sent.append({"args": list(args or []), "task_id": task_id}),
        )
        agent = await _agent(db_session, org_a.org_id)
        workflow = AgentWorkflow(
            org_id=org_a.org_id,
            name="Launch prep",
            steps=[{"agent_id": str(agent.id), "title": "Research"}],
            created_by=org_a.user_id,
        )
        db_session.add(workflow)
        await db_session.commit()

        async with _client(db_session, org_b, "owner") as other:
            assert (await other.post(f"{API}/workflows/{workflow.id}/run")).status_code == 404
        assert sent == []

        async with _client(db_session, org_a, "writer") as c:
            resp = await c.post(f"{API}/workflows/{workflow.id}/run")
        assert resp.status_code == 200, resp.text
        stored = celery_task_id_for_workflow(workflow.id)
        assert sent == [{"args": [str(workflow.id), "writer"], "task_id": stored}]
        await db_session.refresh(workflow)
        assert workflow.celery_task_id == stored
        assert workflow.status == WorkflowStatus.DRAFT  # the worker starts it

        async with _client(db_session, org_a, "owner") as owner:
            await owner.post(f"{API}/emergency-stop")
        async with _client(db_session, org_a, "writer") as c:
            assert (await c.post(f"{API}/workflows/{workflow.id}/run")).status_code == 409


# ---------------------------------------------------------------------------
# T-009: persisted budgets
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("celery_eager", "worker_sessions", "vault")
class TestPersistedBudgets:
    async def test_per_task_limit_refuses_before_any_llm_call(
        self, db_session: AsyncSession, org_a, fake_provider: FakeProvider
    ):
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "owner") as owner:
            put = await owner.put(f"{API}/budgets/org", json={"monthly_usd_limit": 100, "per_task_usd_limit": 0.0001})
            assert put.status_code == 200, put.text
        async with _client(db_session, org_a, "writer") as c:
            resp = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert resp.json()["status"] == "failed"
        task = await _task_row(db_session, resp.json()["task_id"])
        assert "Per-task budget exceeded" in (task.error_message or "")
        assert fake_provider.requests == []

    async def test_monthly_limit_refuses_once_real_spend_reaches_it(
        self, db_session: AsyncSession, org_a, fake_provider: FakeProvider
    ):
        agent = await _agent(db_session, org_a.org_id)
        one_call = CostTracker().calculate_cost(get_settings().DEFAULT_LLM_MODEL, 1200, 800)
        async with _client(db_session, org_a, "admin") as admin:
            # Room for the first call's estimate, not for a second one on top of its real cost.
            await admin.put(f"{API}/budgets/org", json={"monthly_usd_limit": 0.02, "per_task_usd_limit": None})
        async with _client(db_session, org_a, "writer") as c:
            first = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
            assert first.json()["status"] == "awaiting_approval", first.text
            async with _client(db_session, org_a, "viewer") as v:
                budget = (await v.get(f"{API}/budgets/org")).json()
            assert budget["spent_usd_this_month"] == pytest.approx(one_call)
            second = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert second.json()["status"] == "failed"
        task = await _task_row(db_session, second.json()["task_id"])
        assert "Monthly budget exceeded" in (task.error_message or "")
        assert len(fake_provider.requests) == 1

    async def test_budget_survives_a_new_tracker_and_session(self, db_session: AsyncSession, org_a, tenant_ctx):
        org = str(org_a.org_id)
        with tenant_ctx(org_a.org_id):
            first = CostTracker(budget_store=DbBudgetStore(db_session, actor_id=org_a.user_id))
            await first.save_budget(org, monthly_budget_usd=1.0, per_task_budget_usd=0.5)
            await first.record_spend(org, 0.75)
            await db_session.commit()

        async with TestingSessionLocal() as other_session:
            with tenant_ctx(org_a.org_id):
                fresh = CostTracker(budget_store=DbBudgetStore(other_session))
                budget = await fresh.refresh_budget(org)
        assert budget is not None
        assert budget.monthly_budget_usd == 1.0
        assert budget.per_task_budget_usd == 0.5
        assert budget.spent_usd == pytest.approx(0.75)
        assert fresh.check_budget(org, 0.2) is True
        assert fresh.check_budget(org, 0.3) is False  # 0.75 + 0.3 > 1.0
        assert fresh.check_budget(org, 0.0) is True
        # A plain in-memory tracker knows none of it.
        assert CostTracker().get_budget(org).spent_usd == 0.0

    async def test_budget_changes_are_audited_and_admin_only(self, db_session: AsyncSession, org_a):
        async with _client(db_session, org_a, "writer") as writer:
            assert (await writer.put(f"{API}/budgets/org", json={"monthly_usd_limit": 5})).status_code == 403
        async with _client(db_session, org_a, "owner") as owner:
            assert (await owner.put(f"{API}/budgets/org", json={"monthly_usd_limit": 5})).status_code == 200
            assert (await owner.post(f"{API}/emergency-stop")).status_code == 200
            assert (await owner.post(f"{API}/emergency-stop/resume")).status_code == 200
        actions = (await db_session.execute(select(PlatformAuditLog.action))).scalars().all()
        assert "agents.org_budget_updated" in actions
        assert "agents.emergency_stop" in actions
        assert "agents.emergency_stop_resumed" in actions

    async def test_org_budget_is_invisible_to_another_org(self, db_session: AsyncSession, org_a, org_b):
        async with _client(db_session, org_a, "owner") as a:
            await a.put(f"{API}/budgets/org", json={"monthly_usd_limit": 42, "per_task_usd_limit": 1})
        async with _client(db_session, org_b, "owner") as b:
            seen = (await b.get(f"{API}/budgets/org")).json()
        assert seen["org_id"] == str(org_b.org_id)
        assert seen["monthly_usd_limit"] is None
        assert seen["per_task_usd_limit"] is None
        with tenant_bypass("test: both orgs' budget rows"):
            rows = (await db_session.execute(select(AgentOrgBudget))).scalars().all()
        assert [r.org_id for r in rows] == [org_a.org_id]


# ---------------------------------------------------------------------------
# T-010 (D-7): agent create/configure/delete are owner/admin only
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("celery_eager", "worker_sessions", "vault", "fake_provider")
class TestAgentAdminRoles:
    @pytest.mark.parametrize("role", ["writer", "editor"])
    async def test_writer_and_editor_cannot_create_configure_or_delete_an_agent(
        self, db_session: AsyncSession, org_a, role: str
    ):
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, role) as c:
            created = await c.post(
                f"{API}", json={"name": "Mine", "description": "d", "system_prompt": "s", "task_types": []}
            )
            patched = await c.patch(f"{API}/{agent.id}", json={"name": "Renamed"})
            configured = await c.patch(f"{API}/{agent.id}/config", json={"permission_level": "full_autonomous"})
            deleted = await c.delete(f"{API}/{agent.id}")
            run = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert (created.status_code, patched.status_code, configured.status_code, deleted.status_code) == (
            403,
            403,
            403,
            403,
        )
        assert run.status_code == 201, run.text
        await db_session.refresh(agent)
        assert agent.name == "P-02 research agent"
        assert agent.deleted_at is None

    @pytest.mark.parametrize("role", ["owner", "admin"])
    async def test_owner_and_admin_can(self, db_session: AsyncSession, org_a, role: str):
        async with _client(db_session, org_a, role) as c:
            created = await c.post(
                f"{API}", json={"name": "Mine", "description": "d", "system_prompt": "s", "task_types": []}
            )
            assert created.status_code == 201, created.text
            assert created.json()["model_id"] == get_settings().DEFAULT_LLM_MODEL
            agent_id = created.json()["id"]
            assert (await c.patch(f"{API}/{agent_id}", json={"name": "Renamed"})).status_code == 200
            assert (await c.delete(f"{API}/{agent_id}")).status_code == 204
        actions = (await db_session.execute(select(PlatformAuditLog.action))).scalars().all()
        assert {"agents.agent_created", "agents.agent_configured", "agents.agent_deleted"} <= set(actions)


# ---------------------------------------------------------------------------
# T-012: knowledge vault context
# ---------------------------------------------------------------------------


@pytest.mark.usefixtures("celery_eager", "worker_sessions")
class TestKnowledgeContext:
    async def test_vault_results_are_in_the_prompt(
        self, db_session: AsyncSession, org_a, fake_provider: FakeProvider, vault: dict[str, Any]
    ):
        vault["hits"] = [
            {"title": "Reader survey 2026", "content_snippet": "Cozy fantasy readers want recurring bakeries."},
            {"title": "Empty", "content_snippet": ""},
        ]
        agent = await _agent(db_session, org_a.org_id)
        async with _client(db_session, org_a, "writer") as c:
            resp = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert resp.status_code == 201, resp.text
        assert vault["calls"][0]["org_id"] == org_a.org_id
        assert "cozy fantasy" in vault["calls"][0]["query"].lower()
        prompt = fake_provider.requests[0].prompt
        assert "knowledge vault" in prompt
        assert "Reader survey 2026: Cozy fantasy readers want recurring bakeries." in prompt
        task = await _task_row(db_session, resp.json()["task_id"])
        assert task.output_data["knowledge_hits"] == 1

    async def test_vault_failure_runs_the_task_without_context(
        self,
        db_session: AsyncSession,
        org_a,
        fake_provider: FakeProvider,
        vault: dict[str, Any],
        caplog: pytest.LogCaptureFixture,
    ):
        vault["error"] = ConnectionError("elasticsearch is down")
        agent = await _agent(db_session, org_a.org_id)
        with caplog.at_level(logging.WARNING, logger=knowledge_context.__name__):
            async with _client(db_session, org_a, "writer") as c:
                resp = await c.post(f"{API}/{agent.id}/tasks", json=_run_body())
        assert resp.json()["status"] == "awaiting_approval", resp.text
        assert "knowledge vault" not in fake_provider.requests[0].prompt
        assert any("Knowledge vault search failed" in r.getMessage() for r in caplog.records)

    def test_context_respects_the_token_budget(self):
        hits = [{"title": f"Note {i}", "content_snippet": "x" * 4000} for i in range(5)]
        text = knowledge_context.format_context(hits, token_budget=300)
        assert len(text) <= 300 * knowledge_context.CHARS_PER_TOKEN
        assert text.count("\n- ") == 1  # the first hit is truncated to fit; the rest are dropped


# ---------------------------------------------------------------------------
# Default model
# ---------------------------------------------------------------------------


def test_templates_and_new_agents_default_to_the_configured_model():
    model = get_settings().DEFAULT_LLM_MODEL
    assert all(t["default_config"]["model"] == model for t in list_templates())
    assert get_template("market-research")["default_config"]["model"] == model
    assert "claude-sonnet-4-5-20250929" not in str(list_templates())
