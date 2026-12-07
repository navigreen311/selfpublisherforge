"""FX-04: agent routes live at a single /api/v1/agents prefix, with real roles.

On main, nine routes were declared as "/agents/..." inside a router that
main.py already mounts at "/api/v1/agents", so they lived at
/api/v1/agents/agents/... and every frontend call to them 404'd. They also
required role "member", which no token carries, so they 403'd for everyone.

FRONTEND_CALLS mirrors every URL in frontend/src/modules/agents/hooks.ts and
TaskExecutionView.tsx. Each must match a backend route; the old double-prefix
paths must not.
"""

from __future__ import annotations

import re
import uuid

import pytest
import pytest_asyncio
from httpx import ASGITransport, AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.dependencies import get_current_user
from app.database import Base, get_db
from app.main import create_app
from app.modules.agent_system import executor as executor_module
from app.modules.agent_system import knowledge_context
from app.modules.agent_system.models import (
    Agent,
    AgentTask,
    AgentType,
    PermissionLevel,
    TaskStatus,
)
from app.modules.llm_orchestration.cost_tracker import CostTracker
from app.modules.llm_orchestration.providers.base import BaseLLMProvider, LLMRequest, LLMResponse
from app.modules.llm_orchestration.router_config import ProviderName
from app.tasks import agent_system as agent_tasks
from tests.conftest import TestingSessionLocal
from tests.conftest import engine as test_engine
from tests.tenant_helpers import as_tenant_user

# Q-01: these tables are tenant tables now; the module calls services and
# reads rows directly with explicit org ids, outside any request.
pytestmark = pytest.mark.usefixtures("tenant_bypass")


ORG = uuid.UUID("00000000-0000-0000-0000-00000000f401")
OTHER_ORG = uuid.UUID("00000000-0000-0000-0000-00000000f402")
USER = uuid.UUID("00000000-0000-0000-0000-00000000f403")
A = "11111111-1111-1111-1111-111111111111"  # an agent id
T = "22222222-2222-2222-2222-222222222222"  # a task id

# (method, url) for every agent API call the frontend makes.
FRONTEND_CALLS = [
    ("GET", "/api/v1/agents"),
    ("GET", f"/api/v1/agents/{A}/config"),
    ("PATCH", f"/api/v1/agents/{A}/config"),
    ("POST", "/api/v1/agents/tasks"),
    ("GET", f"/api/v1/agents/tasks/{T}"),
    ("GET", "/api/v1/agents/tasks"),
    ("POST", f"/api/v1/agents/tasks/{T}/approve"),
    ("POST", f"/api/v1/agents/tasks/{T}/reject"),
    ("POST", f"/api/v1/agents/tasks/{T}/cancel"),
    ("POST", "/api/v1/agents/workflows"),
    ("GET", "/api/v1/agents/workflows"),
    ("GET", "/api/v1/agents/budgets"),
    ("PATCH", f"/api/v1/agents/budgets?agent_id={A}"),
    ("POST", "/api/v1/agents/emergency-stop"),
    ("GET", "/api/v1/agents/audit"),
    ("POST", f"/api/v1/agents/{A}/tasks"),
    ("POST", f"/api/v1/agents/tasks/{T}/rate"),
    ("POST", f"/api/v1/agents/tasks/{T}/regenerate"),
    ("POST", f"/api/v1/agents/tasks/{T}/stop"),
    ("GET", "/api/v1/agents/usage?period=30d"),
    ("PATCH", f"/api/v1/agents/{A}"),
    ("POST", "/api/v1/agents"),
    ("DELETE", f"/api/v1/agents/{A}"),
    ("GET", f"/api/v1/agents/tasks/{T}/stream"),
]

# Where the nine broken routes used to live.
OLD_DOUBLE_PREFIX = [
    ("POST", f"/api/v1/agents/agents/{A}/tasks"),
    ("POST", f"/api/v1/agents/agents/tasks/{T}/regenerate"),
    ("POST", f"/api/v1/agents/agents/tasks/{T}/rate"),
    ("POST", f"/api/v1/agents/agents/tasks/{T}/stop"),
    ("GET", f"/api/v1/agents/agents/tasks/{T}/stream"),
    ("GET", "/api/v1/agents/agents/usage"),
    ("PATCH", f"/api/v1/agents/agents/{A}"),
    ("POST", "/api/v1/agents/agents"),
    ("DELETE", f"/api/v1/agents/agents/{A}"),
]


@pytest.fixture(scope="module")
def openapi_paths() -> dict:
    return create_app().openapi()["paths"]


def _matching_template(paths: dict, method: str, url: str) -> str | None:
    """The mounted path template that serves ``method url``, if any.

    Static templates are tried before parametrised ones, as the router does
    for these paths (static routes are declared first in router.py).
    """
    path = url.split("?", 1)[0]
    templates = sorted(paths, key=lambda t: t.count("{"))
    for template in templates:
        pattern = "^" + re.sub(r"\{[^/}]+\}", "[^/]+", template) + "$"
        if re.match(pattern, path) and method.lower() in paths[template]:
            return template
    return None


@pytest.mark.parametrize(("method", "url"), FRONTEND_CALLS)
def test_frontend_url_matches_a_backend_route(openapi_paths: dict, method: str, url: str):
    template = _matching_template(openapi_paths, method, url)
    assert template is not None, f"{method} {url} has no backend route"
    assert "/agents/agents" not in template


@pytest.mark.parametrize(("method", "url"), OLD_DOUBLE_PREFIX)
def test_old_double_prefix_path_is_gone(openapi_paths: dict, method: str, url: str):
    assert _matching_template(openapi_paths, method, url) is None


def test_no_agent_route_repeats_the_prefix(openapi_paths: dict):
    paths = [p for p in openapi_paths if p.startswith("/api/v1/agents")]
    assert paths, "agent router not mounted"
    assert not [p for p in paths if p.startswith("/api/v1/agents/agents")]


@pytest.mark.parametrize(("method", "url"), OLD_DOUBLE_PREFIX)
async def test_old_double_prefix_path_404s_over_http(method: str, url: str):
    app = create_app()
    app.dependency_overrides[get_current_user] = as_tenant_user(
        lambda: {"user_id": USER, "org_id": ORG, "role": "admin"}
    )
    async with AsyncClient(transport=ASGITransport(app=app), base_url="http://test") as c:
        resp = await c.request(method, url, json={})
    assert resp.status_code in (404, 405), resp.text


# ---------------------------------------------------------------------------
# HTTP behaviour: roles, 404s and the kill switch
# ---------------------------------------------------------------------------


@pytest_asyncio.fixture
async def db() -> AsyncSession:
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.create_all)
    async with TestingSessionLocal() as session:
        yield session
    async with test_engine.begin() as conn:
        await conn.run_sync(Base.metadata.drop_all)


class _FakeProvider(BaseLLMProvider):
    """Answers every request locally -- no network, no API key."""

    @property
    def provider_name(self) -> str:
        return "anthropic"

    async def generate(self, request: LLMRequest) -> LLMResponse:
        return LLMResponse(
            model_id=request.model_id,
            content="A short, real-shaped answer from the fake provider.",
            input_tokens=10,
            output_tokens=20,
            total_tokens=30,
            finish_reason="end_turn",
        )

    async def generate_stream(self, request: LLMRequest):  # pragma: no cover
        raise NotImplementedError

    async def health_check(self) -> bool:  # pragma: no cover
        return True


@pytest.fixture(autouse=True)
def real_executor(monkeypatch: pytest.MonkeyPatch, celery_eager) -> None:
    """P-02: run routes enqueue to the real executor. Run it eagerly, on the
    test database, with a fake LLM provider and an empty knowledge vault."""
    monkeypatch.setattr(agent_tasks, "async_session", TestingSessionLocal)
    monkeypatch.setattr(
        executor_module, "build_default_providers", lambda *a, **k: {ProviderName.ANTHROPIC: _FakeProvider()}
    )

    async def _no_hits(*_a, **_k):
        return []

    async def _no_redis(self, **_k):
        return None

    monkeypatch.setattr(knowledge_context, "search_vault", _no_hits)
    monkeypatch.setattr(CostTracker, "_persist_to_redis", _no_redis)


def _client_factory(db: AsyncSession):
    def make(role: str, org_id: uuid.UUID = ORG) -> AsyncClient:
        app = create_app()

        async def override_get_db():
            yield db

        app.dependency_overrides[get_db] = override_get_db
        app.dependency_overrides[get_current_user] = as_tenant_user(
            lambda: {"user_id": USER, "org_id": org_id, "role": role}
        )
        return AsyncClient(transport=ASGITransport(app=app), base_url="http://test")

    return make


@pytest_asyncio.fixture
async def agent(db: AsyncSession) -> Agent:
    a = Agent(
        org_id=ORG,
        agent_type=AgentType.RESEARCH,
        name="FX-04 route agent",
        permission_level=PermissionLevel.DRAFT_ONLY,
        model_id="test-model",
        max_tokens=100,
        temperature=0.5,
        config={"is_custom": True},
    )
    db.add(a)
    await db.flush()
    await db.refresh(a)
    return a


async def _make_task(db: AsyncSession, agent: Agent, status: TaskStatus) -> AgentTask:
    t = AgentTask(org_id=agent.org_id, agent_id=agent.id, title="t", status=status, created_by=USER)
    db.add(t)
    await db.flush()
    await db.refresh(t)
    return t


class TestRoles:
    @pytest.mark.parametrize("role", ["owner", "admin", "editor", "writer"])
    async def test_write_roles_can_create_and_run_a_task(self, db: AsyncSession, agent: Agent, role: str):
        async with _client_factory(db)(role) as c:
            resp = await c.post(
                f"/api/v1/agents/{agent.id}/tasks",
                json={"task_type": "research", "instructions": "go"},
            )
        assert resp.status_code == 201, resp.text
        assert resp.json()["status"] == TaskStatus.AWAITING_APPROVAL.value

    async def test_viewer_cannot_create_a_task(self, db: AsyncSession, agent: Agent):
        async with _client_factory(db)("viewer") as c:
            r1 = await c.post(f"/api/v1/agents/{agent.id}/tasks", json={"task_type": "research", "instructions": "x"})
            r2 = await c.post("/api/v1/agents/tasks", json={"agent_id": str(agent.id), "title": "x"})
        assert r1.status_code == 403
        assert r2.status_code == 403
        count = (await db.execute(select(AgentTask))).scalars().all()
        assert count == []

    async def test_viewer_can_read(self, db: AsyncSession, agent: Agent):
        task = await _make_task(db, agent, TaskStatus.AWAITING_APPROVAL)
        async with _client_factory(db)("viewer") as c:
            assert (await c.get("/api/v1/agents/usage?period=7d")).status_code == 200
            assert (await c.get(f"/api/v1/agents/tasks/{task.id}")).status_code == 200
            assert (await c.get("/api/v1/agents/emergency-stop")).status_code == 200
            stream = await c.get(f"/api/v1/agents/tasks/{task.id}/stream")
            assert stream.status_code == 200
            assert '"completed"' in stream.text

    @pytest.mark.parametrize("role", ["editor", "writer", "viewer"])
    async def test_only_owner_admin_can_emergency_stop_or_resume(self, db: AsyncSession, role: str):
        async with _client_factory(db)(role) as c:
            assert (await c.post("/api/v1/agents/emergency-stop")).status_code == 403
            assert (await c.post("/api/v1/agents/emergency-stop/resume")).status_code == 403

    async def test_writer_extended_endpoints_resolve(self, db: AsyncSession, agent: Agent):
        """The formerly double-prefixed write endpoints answer at the single prefix."""
        task = await _make_task(db, agent, TaskStatus.AWAITING_APPROVAL)
        async with _client_factory(db)("writer") as c:
            assert (await c.post(f"/api/v1/agents/tasks/{task.id}/rate", json={"rating": 4})).status_code == 200
            assert (await c.post(f"/api/v1/agents/tasks/{task.id}/approve")).status_code == 200
            assert (await c.post(f"/api/v1/agents/tasks/{task.id}/regenerate")).status_code == 200
            assert (await c.post(f"/api/v1/agents/tasks/{task.id}/stop")).status_code == 200
        # Creating, configuring and deleting agents is owner/admin only (D-7, P-02).
        async with _client_factory(db)("admin") as c:
            created = await c.post(
                "/api/v1/agents",
                json={"name": "Custom", "description": "d", "system_prompt": "s", "task_types": []},
            )
            assert created.status_code == 201, created.text
            new_id = created.json()["id"]
            renamed = await c.patch(f"/api/v1/agents/{new_id}", json={"name": "Renamed"})
            assert renamed.status_code == 200, renamed.text
            # A partial PATCH must not null out fields it did not send...
            assert renamed.json()["model_id"] == get_settings().DEFAULT_LLM_MODEL
            # ...and a settings change must not drop is_custom (else delete would refuse).
            tuned = await c.patch(f"/api/v1/agents/{new_id}", json={"monthly_budget": 50.0})
            assert tuned.status_code == 200, tuned.text
            assert tuned.json()["config"]["is_custom"] is True
            assert tuned.json()["config"]["monthly_budget"] == 50.0
            assert (await c.delete(f"/api/v1/agents/{new_id}")).status_code == 204


class TestKillSwitchHttp:
    async def test_stop_refuses_new_work_until_resume_and_spares_other_org(self, db: AsyncSession, agent: Agent):
        make = _client_factory(db)
        running = await _make_task(db, agent, TaskStatus.RUNNING)
        other_agent = Agent(
            org_id=OTHER_ORG,
            agent_type=AgentType.RESEARCH,
            name="other org agent",
            permission_level=PermissionLevel.DRAFT_ONLY,
            model_id="m",
            max_tokens=100,
            temperature=0.5,
        )
        db.add(other_agent)
        await db.flush()
        other_running = await _make_task(db, other_agent, TaskStatus.RUNNING)

        async with make("admin") as admin:
            stop = await admin.post("/api/v1/agents/emergency-stop")
            assert stop.status_code == 200
            assert stop.json()["emergency_stop_active"] is True
            assert (await admin.get("/api/v1/agents/emergency-stop")).json()["emergency_stop_active"] is True

        await db.refresh(running)
        await db.refresh(other_running)
        assert running.status == TaskStatus.CANCELLED
        assert other_running.status == TaskStatus.RUNNING

        async with make("writer") as writer:
            refused = await writer.post(
                f"/api/v1/agents/{agent.id}/tasks", json={"task_type": "research", "instructions": "x"}
            )
            assert refused.status_code == 409
            refused2 = await writer.post("/api/v1/agents/tasks", json={"agent_id": str(agent.id), "title": "x"})
            assert refused2.status_code == 409

        async with make("writer", OTHER_ORG) as other_writer:
            ok = await other_writer.post(
                f"/api/v1/agents/{other_agent.id}/tasks", json={"task_type": "research", "instructions": "x"}
            )
            assert ok.status_code == 201, ok.text

        async with make("owner") as owner:
            resumed = await owner.post("/api/v1/agents/emergency-stop/resume")
            assert resumed.status_code == 200
            assert resumed.json()["emergency_stop_active"] is False

        async with make("writer") as writer:
            again = await writer.post(
                f"/api/v1/agents/{agent.id}/tasks", json={"task_type": "research", "instructions": "x"}
            )
            assert again.status_code == 201, again.text

        # Resuming does not revive what the stop cancelled.
        await db.refresh(running)
        assert running.status == TaskStatus.CANCELLED

    async def test_regenerate_refuses_cancelled_task(self, db: AsyncSession, agent: Agent):
        task = await _make_task(db, agent, TaskStatus.CANCELLED)
        async with _client_factory(db)("writer") as c:
            resp = await c.post(f"/api/v1/agents/tasks/{task.id}/regenerate")
        assert resp.status_code == 409
        await db.refresh(task)
        assert task.status == TaskStatus.CANCELLED
