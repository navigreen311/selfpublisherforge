"""Feature flags with per-organization overrides (P-19, slot 18).

* ``feature_flags`` — one row per flag key: its global ``enabled`` value and a
  description. The admin feature-flag endpoints used to return ``[]`` and echo
  writes back without storing anything.
* ``feature_flag_overrides`` — one organization's override of a flag
  (unique per flag + org). A tenant table (``TenantModel``: ``org_id`` with no
  FK, like every tenant table); removed with its flag by FK cascade.

Revision ID: 044_slot_18
Revises: 043_slot_17
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "044_slot_18"
down_revision = "043_slot_17"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "feature_flags",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("key", sa.String(length=100), nullable=False),
        sa.Column("enabled", sa.Boolean(), server_default=sa.text("false"), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("key", name="uq_feature_flags_key"),
    )
    op.create_table(
        "feature_flag_overrides",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.func.now(), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("flag_id", sa.Uuid(), nullable=False),
        sa.Column("enabled", sa.Boolean(), nullable=False),
        sa.Column("updated_by", sa.Uuid(), nullable=True),
        sa.ForeignKeyConstraint(["flag_id"], ["feature_flags.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("flag_id", "org_id", name="uq_feature_flag_overrides_flag_org"),
    )
    op.create_index("ix_feature_flag_overrides_org_id", "feature_flag_overrides", ["org_id"])
    op.create_index("ix_feature_flag_overrides_flag_id", "feature_flag_overrides", ["flag_id"])


def downgrade() -> None:
    op.drop_index("ix_feature_flag_overrides_flag_id", table_name="feature_flag_overrides")
    op.drop_index("ix_feature_flag_overrides_org_id", table_name="feature_flag_overrides")
    op.drop_table("feature_flag_overrides")
    op.drop_table("feature_flags")
