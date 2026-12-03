"""Agent emergency stop: per-org kill switch + Celery ids to revoke (FX-04).

The emergency stop used to only write CANCELLED onto task and workflow rows.
Running work did not notice and queued Celery messages still ran. Two things
were missing from the schema:

* ``agent_org_controls`` — one row per organization holding the kill switch.
  While ``emergency_stop_active`` is true, runners cancel themselves at their
  next checkpoint and no new agent task or workflow can be created, until an
  owner/admin resumes. No row means the org has never been stopped.
* ``agent_tasks.celery_task_id`` / ``agent_workflows.celery_task_id`` — the id
  of the Celery message that will run the row, so the stop revokes exactly the
  stopped org's queued messages.

Revision ID: 028_slot_02
Revises: 027_slot_01
Create Date: 2026-09-13
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "028_slot_02"
down_revision = "027_slot_01"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "agent_org_controls",
        sa.Column("org_id", postgresql.UUID(as_uuid=True), nullable=False),
        sa.Column("emergency_stop_active", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("stopped_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("stopped_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("resumed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("resumed_by", postgresql.UUID(as_uuid=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("org_id"),
    )
    op.add_column("agent_tasks", sa.Column("celery_task_id", sa.String(length=255), nullable=True))
    op.add_column("agent_workflows", sa.Column("celery_task_id", sa.String(length=255), nullable=True))


def downgrade() -> None:
    op.drop_column("agent_workflows", "celery_task_id")
    op.drop_column("agent_tasks", "celery_task_id")
    op.drop_table("agent_org_controls")
