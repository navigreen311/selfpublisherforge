"""Persisted per-organization agent budgets (P-02, T-009).

The LLM cost tracker used to keep org budgets in a dict on each instance: a
new instance (one per agent run) started at $0 spent against an invented $100
limit, so nothing was ever enforced. Budgets now live in ``agent_org_budgets``
and this module is the only code that reads or writes them:

* ``DbBudgetStore`` implements ``cost_tracker.BudgetStore`` over one session,
  so ``CostTracker(budget_store=DbBudgetStore(db))`` checks and accumulates
  against the database.
* ``get_org_budget`` / ``set_org_budget`` back the HTTP API. Setting a budget
  is written to the agent audit trail and the platform audit log.

Spend is accumulated with a single ``UPDATE ... SET spent = spent + :cost``,
so two workers recording at once cannot lose an increment. The month rolls
over on the calendar month (UTC): the first write in a new month resets the
spend to zero before adding.
"""

from __future__ import annotations

import uuid
from datetime import UTC, date, datetime
from decimal import Decimal

from sqlalchemy import select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit as record_platform_audit
from app.modules.agent_system.audit import record_audit
from app.modules.agent_system.models import AgentOrgBudget, AuditAction
from app.modules.llm_orchestration.cost_tracker import OrgBudget

_MICRO = Decimal("0.000001")


def _month_start(today: date | None = None) -> date:
    d = today or datetime.now(UTC).date()
    return d.replace(day=1)


def _usd(value: float | Decimal | None) -> Decimal | None:
    if value is None:
        return None
    return Decimal(str(value)).quantize(_MICRO)


def to_org_budget(row: AgentOrgBudget) -> OrgBudget:
    """The cost tracker's view of a persisted budget row."""
    spent = row.spent_usd_this_month or Decimal("0")
    if row.period_start is not None and row.period_start < _month_start():
        spent = Decimal("0")  # a new month has started; the next write resets it
    monthly = row.monthly_usd_limit
    return OrgBudget(
        org_id=str(row.org_id),
        monthly_budget_usd=float(monthly) if monthly is not None else 0.0,
        spent_usd=float(spent),
        period_start=datetime.combine(_month_start(), datetime.min.time(), tzinfo=UTC),
        per_task_budget_usd=float(row.per_task_usd_limit) if row.per_task_usd_limit is not None else None,
        has_monthly_limit=monthly is not None,
    )


async def get_org_budget(db: AsyncSession, org_id: uuid.UUID) -> AgentOrgBudget | None:
    result = await db.execute(select(AgentOrgBudget).where(AgentOrgBudget.org_id == org_id))
    return result.scalar_one_or_none()


async def _get_or_create(db: AsyncSession, org_id: uuid.UUID) -> AgentOrgBudget:
    row = await get_org_budget(db, org_id)
    if row is None:
        row = AgentOrgBudget(org_id=org_id, period_start=_month_start(), spent_usd_this_month=Decimal("0"))
        db.add(row)
        await db.flush()
    return row


async def add_org_spend(db: AsyncSession, org_id: uuid.UUID, cost_usd: float | Decimal) -> AgentOrgBudget:
    """Accumulate real executor cost into the org's current month (atomic)."""
    row = await _get_or_create(db, org_id)
    month = _month_start()
    if row.period_start < month:
        await db.execute(
            update(AgentOrgBudget)
            .where(
                AgentOrgBudget.org_id == org_id,
                AgentOrgBudget.id == row.id,
                AgentOrgBudget.period_start < month,
            )
            .values(spent_usd_this_month=Decimal("0"), period_start=month)
            .execution_options(synchronize_session=False)
        )
    amount = _usd(cost_usd) or Decimal("0")
    await db.execute(
        update(AgentOrgBudget)
        .where(AgentOrgBudget.org_id == org_id, AgentOrgBudget.id == row.id)
        .values(spent_usd_this_month=AgentOrgBudget.spent_usd_this_month + amount)
        .execution_options(synchronize_session=False)
    )
    await db.refresh(row, attribute_names=["spent_usd_this_month", "period_start"])
    return row


async def set_org_budget(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    monthly_usd_limit: float | Decimal | None,
    per_task_usd_limit: float | Decimal | None,
    actor_id: uuid.UUID | None,
    ip_address: str | None = None,
) -> AgentOrgBudget:
    """Set the org's limits (``None`` = no limit) and audit the change."""
    row = await _get_or_create(db, org_id)
    before = {
        "monthly_usd_limit": str(row.monthly_usd_limit) if row.monthly_usd_limit is not None else None,
        "per_task_usd_limit": str(row.per_task_usd_limit) if row.per_task_usd_limit is not None else None,
    }
    row.monthly_usd_limit = _usd(monthly_usd_limit)
    row.per_task_usd_limit = _usd(per_task_usd_limit)
    row.updated_by = actor_id
    await db.flush()
    after = {
        "monthly_usd_limit": str(row.monthly_usd_limit) if row.monthly_usd_limit is not None else None,
        "per_task_usd_limit": str(row.per_task_usd_limit) if row.per_task_usd_limit is not None else None,
    }
    if actor_id is not None:
        await record_audit(
            db,
            org_id=org_id,
            action=AuditAction.BUDGET_UPDATED,
            actor_id=actor_id,
            resource_type="agent_org_budget",
            resource_id=row.id,
            details={"before": before, "after": after},
            ip_address=ip_address,
        )
    await record_platform_audit(
        db,
        actor_user_id=actor_id,
        org_id=org_id,
        action="agents.org_budget_updated",
        target_type="agent_org_budget",
        target_id=row.id,
        metadata={"before": before, "after": after},
        ip=ip_address,
    )
    return row


class DbBudgetStore:
    """``cost_tracker.BudgetStore`` over one database session."""

    def __init__(self, db: AsyncSession, *, actor_id: uuid.UUID | None = None) -> None:
        self._db = db
        self._actor_id = actor_id

    async def load(self, org_id: str) -> OrgBudget | None:
        row = await get_org_budget(self._db, uuid.UUID(str(org_id)))
        return to_org_budget(row) if row is not None else None

    async def add_spend(self, org_id: str, cost_usd: float) -> OrgBudget:
        row = await add_org_spend(self._db, uuid.UUID(str(org_id)), cost_usd)
        return to_org_budget(row)

    async def save(
        self,
        org_id: str,
        *,
        monthly_budget_usd: float | None,
        per_task_budget_usd: float | None,
    ) -> OrgBudget:
        row = await set_org_budget(
            self._db,
            uuid.UUID(str(org_id)),
            monthly_usd_limit=monthly_budget_usd,
            per_task_usd_limit=per_task_budget_usd,
            actor_id=self._actor_id,
        )
        return to_org_budget(row)
