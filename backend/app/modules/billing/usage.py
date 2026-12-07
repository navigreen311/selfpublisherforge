"""Real usage counts for plan limits (billing usage, admin usage, tier checks).

The usage endpoint used to read ``projects_count`` and ``ai_generations_today``
off the organizations row — columns no model or migration ever had — so every
org reported 0 of everything. These functions count the rows that exist.

* **Projects**: live (not soft-deleted) rows in ``projects`` for the org.
* **AI generations today**: there is no persisted LLM usage table (the cost
  tracker keeps request records in Redis / process memory, ADR-004 audit), so
  the durable record of an AI generation is an ``agent_tasks`` row that
  consumed tokens. Counted from UTC midnight. ``AI_GENERATIONS_BASIS`` states
  this on every surface that shows the number.
"""

from __future__ import annotations

from datetime import UTC, datetime
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.tenant import tenant_context
from app.models.project import Project
from app.modules.agent_system.models import AgentTask

AI_GENERATIONS_BASIS = "agent tasks that consumed LLM tokens since 00:00 UTC (agent_tasks.tokens_used > 0)"
PROJECTS_BASIS = "projects not deleted (projects.deleted_at IS NULL)"


def utc_day_start(now: datetime | None = None) -> datetime:
    """Midnight UTC of ``now`` (default: the current moment)."""
    current = now or datetime.now(UTC)
    return current.astimezone(UTC).replace(hour=0, minute=0, second=0, microsecond=0)


async def count_projects(db: AsyncSession, org_id: UUID) -> int:
    """Live projects owned by ``org_id``.

    ``projects`` is a tenant table; the count runs in ``org_id``'s tenant
    context (and filters by it explicitly), so it is correct whether the
    caller is the org itself, a platform admin, or a webhook.
    """
    with tenant_context(org_id):
        total = await db.scalar(
            select(func.count()).select_from(Project).where(Project.org_id == org_id, Project.deleted_at.is_(None))
        )
    return int(total or 0)


async def count_ai_generations_today(db: AsyncSession, org_id: UUID, *, now: datetime | None = None) -> int:
    """AI generations ``org_id`` ran since midnight UTC (see module docstring).

    ``agent_tasks`` is a tenant table (Q-01): like ``count_projects``, the
    count runs in ``org_id``'s context, so a platform admin or a webhook
    counting another org gets that org's number, not their own org's.
    """
    with tenant_context(org_id):
        total = await db.scalar(
            select(func.count())
            .select_from(AgentTask)
            .where(
                AgentTask.org_id == org_id,
                AgentTask.tokens_used > 0,
                AgentTask.created_at >= utc_day_start(now),
                AgentTask.deleted_at.is_(None),
            )
        )
    return int(total or 0)


async def count_ai_tokens_since(db: AsyncSession, org_id: UUID, since: datetime) -> int:
    """LLM tokens ``org_id``'s agent tasks consumed since ``since``."""
    with tenant_context(org_id):
        total = await db.scalar(
            select(func.coalesce(func.sum(AgentTask.tokens_used), 0)).where(
                AgentTask.org_id == org_id,
                AgentTask.created_at >= since,
                AgentTask.deleted_at.is_(None),
            )
        )
    return int(total or 0)
