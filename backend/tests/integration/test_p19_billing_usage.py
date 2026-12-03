"""P-19 / T-042 — billing usage counts real rows.

On main ``get_usage_stats`` read ``projects_count`` / ``ai_generations_today``
off the organizations row (columns no model has), so every org reported 0.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest

from app.config import get_settings
from app.models.project import Project, ProjectType
from app.modules.agent_system.models import AgentTask
from app.modules.billing import usage

USAGE = f"{get_settings().API_V1_PREFIX}/billing/usage"


async def _seed(db, org_id: uuid.UUID, user_id: uuid.UUID, *, projects: int, deleted: int, generations: int) -> None:
    now = datetime.now(UTC)
    for i in range(projects):
        db.add(Project(org_id=org_id, title=f"Live {i}", type=ProjectType.BOOK))
    for i in range(deleted):
        db.add(Project(org_id=org_id, title=f"Gone {i}", type=ProjectType.BOOK, deleted_at=now))
    agent_id = uuid.uuid4()
    for i in range(generations):
        db.add(AgentTask(org_id=org_id, agent_id=agent_id, title=f"gen {i}", created_by=user_id, tokens_used=120))
    # Not generations: no tokens used, yesterday's, and a deleted task.
    db.add(AgentTask(org_id=org_id, agent_id=agent_id, title="queued", created_by=user_id, tokens_used=0))
    db.add(
        AgentTask(
            org_id=org_id,
            agent_id=agent_id,
            title="yesterday",
            created_by=user_id,
            tokens_used=500,
            created_at=usage.utc_day_start() - timedelta(minutes=1),
        )
    )
    db.add(
        AgentTask(org_id=org_id, agent_id=agent_id, title="deleted", created_by=user_id, tokens_used=9, deleted_at=now)
    )
    await db.commit()


@pytest.mark.asyncio
async def test_usage_endpoint_counts_projects_and_generations(client, db_session, org_a, org_b):
    await _seed(db_session, org_a.org_id, org_a.user_id, projects=3, deleted=2, generations=4)
    await _seed(db_session, org_b.org_id, org_b.user_id, projects=1, deleted=0, generations=1)

    resp = await client.get(USAGE, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    data = resp.json()
    assert data["projects_used"] == 3
    assert data["ai_generations_used_today"] == 4
    assert data["projects_limit"] == 1  # free plan
    assert "agent_tasks" in data["basis"]["ai_generations_used_today"]
    assert "projects" in data["basis"]["projects_used"]

    # Org B sees its own numbers, not org A's (and not a platform total).
    data_b = (await client.get(USAGE, headers=org_b.headers)).json()
    assert (data_b["projects_used"], data_b["ai_generations_used_today"]) == (1, 1)


@pytest.mark.asyncio
async def test_count_helpers_scope_to_one_org_without_a_request(db_session, org_a, org_b):
    """The helpers set the org's tenant context themselves (webhooks, admin)."""
    await _seed(db_session, org_a.org_id, org_a.user_id, projects=2, deleted=1, generations=2)
    assert await usage.count_projects(db_session, org_a.org_id) == 2
    assert await usage.count_projects(db_session, org_b.org_id) == 0
    assert await usage.count_ai_generations_today(db_session, org_a.org_id) == 2
    assert await usage.count_ai_generations_today(db_session, org_b.org_id) == 0
    assert await usage.count_ai_tokens_since(db_session, org_a.org_id, usage.utc_day_start()) == 240
