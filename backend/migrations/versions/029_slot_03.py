"""Agent budgets persisted per organization; task cost at micro-dollar precision (P-02).

* ``agent_org_budgets`` — one row per organization: an optional monthly USD
  limit, an optional per-task USD limit, and the month's accumulated spend
  (from the real executor's cost). The LLM cost tracker used to keep org
  budgets in a dict on each instance, so every new instance started at $0
  spent against an invented $100 limit and nothing was ever enforced.
* ``agent_tasks.cost_usd`` widens from ``Numeric(10, 2)`` to ``Numeric(12, 6)``:
  a typical agent call costs fractions of a cent, which two decimals rounded
  to $0.00.

Revision ID: 029_slot_03
Revises: 028_slot_02
Create Date: 2026-09-13
"""

import sqlalchemy as sa
from alembic import op

revision = "029_slot_03"
down_revision = "028_slot_02"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_org_budgets",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("monthly_usd_limit", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column("per_task_usd_limit", sa.Numeric(precision=12, scale=6), nullable=True),
        sa.Column(
            "spent_usd_this_month",
            sa.Numeric(precision=12, scale=6),
            server_default=sa.text("0"),
            nullable=False,
        ),
        sa.Column("period_start", sa.Date(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", name="uq_agent_org_budgets_org_id"),
    )
    op.create_index("ix_agent_org_budgets_org_id", "agent_org_budgets", ["org_id"])
    op.alter_column(
        "agent_tasks",
        "cost_usd",
        type_=sa.Numeric(precision=12, scale=6),
        existing_type=sa.Numeric(precision=10, scale=2),
        existing_nullable=False,
    )


def downgrade() -> None:
    op.alter_column(
        "agent_tasks",
        "cost_usd",
        type_=sa.Numeric(precision=10, scale=2),
        existing_type=sa.Numeric(precision=12, scale=6),
        existing_nullable=False,
    )
    op.drop_index("ix_agent_org_budgets_org_id", table_name="agent_org_budgets")
    op.drop_table("agent_org_budgets")
