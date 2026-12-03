"""Per-user preferences, favorites, and per-org integration connections (P-22).

Fills migration slot 19.

* ``user_preferences`` -- one row per user (theme, language, default landing
  page, date format, the project the onboarding wizard created).
* ``favorites`` -- pinned books/projects/pages, private to the user.
* ``integration_connections`` -- one row per (org, provider); credentials only
  as a Fernet token, never in plaintext.

Onboarding progress uses the existing ``users.onboarding_state`` column; no
change to ``users``.

Revision ID: 045_slot_19
Revises: 044_slot_18
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "045_slot_19"
down_revision = "044_slot_18"
branch_labels = None
depends_on = None


def _base_columns() -> list[sa.Column]:
    return [
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), sa.ForeignKey("organizations.id", ondelete="CASCADE"), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
    ]


def upgrade() -> None:
    op.create_table(
        "user_preferences",
        *_base_columns(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("theme", sa.String(length=10), server_default="system", nullable=False),
        sa.Column("language", sa.String(length=10), server_default="en", nullable=False),
        sa.Column("default_landing_page", sa.String(length=100), server_default="/dashboard", nullable=False),
        sa.Column("date_format", sa.String(length=20), server_default="MMM d, yyyy", nullable=False),
        sa.Column(
            "onboarding_project_id",
            sa.Uuid(),
            sa.ForeignKey("projects.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_user_preferences_org_id", "user_preferences", ["org_id"])
    op.create_index("ix_user_preferences_user_id", "user_preferences", ["user_id"], unique=True)

    op.create_table(
        "favorites",
        *_base_columns(),
        sa.Column("user_id", sa.Uuid(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("item_type", sa.String(length=20), nullable=False),
        sa.Column("item_id", sa.String(length=255), nullable=False),
        sa.Column("label", sa.String(length=255), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("user_id", "item_type", "item_id", name="uq_favorites_user_item"),
        sa.CheckConstraint("item_type IN ('book', 'project', 'page')", name="ck_favorites_item_type"),
    )
    op.create_index("ix_favorites_org_id", "favorites", ["org_id"])
    op.create_index("ix_favorites_user_id", "favorites", ["user_id"])

    op.create_table(
        "integration_connections",
        *_base_columns(),
        sa.Column("provider", sa.String(length=50), nullable=False),
        sa.Column("credentials_encrypted", sa.Text(), nullable=False),
        sa.Column("hint", sa.String(length=16), nullable=True),
        sa.Column("connected_by", sa.Uuid(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True),
        sa.Column("last_tested_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("last_test_ok", sa.Boolean(), nullable=True),
        sa.Column("last_test_message", sa.String(length=255), nullable=True),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("org_id", "provider", name="uq_integration_connections_org_provider"),
    )
    op.create_index("ix_integration_connections_org_id", "integration_connections", ["org_id"])


def downgrade() -> None:
    op.drop_index("ix_integration_connections_org_id", table_name="integration_connections")
    op.drop_table("integration_connections")
    op.drop_index("ix_favorites_user_id", table_name="favorites")
    op.drop_index("ix_favorites_org_id", table_name="favorites")
    op.drop_table("favorites")
    op.drop_index("ix_user_preferences_user_id", table_name="user_preferences")
    op.drop_index("ix_user_preferences_org_id", table_name="user_preferences")
    op.drop_table("user_preferences")
