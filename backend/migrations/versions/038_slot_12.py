"""Pen-name profiles and project tags (P-09: roadmap P-20 + P-26).

Fills migration slot 12 for P-09.

* ``pen_name_profiles`` -- one row per pen name: photo URL, website and the
  org's default flag. ``pen_names`` itself (in ``app/models/project.py``)
  is unchanged; see ``app/modules/pen_names/models.py`` for why.
  A partial unique index allows at most one live default per org.
* ``project_tags`` -- organising labels the projects list bulk-applies and
  filters by, one row per (project, tag).

Revision ID: 038_slot_12
Revises: 037_slot_11
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op

revision = "038_slot_12"
down_revision = "037_slot_11"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.create_table(
        "pen_name_profiles",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("pen_name_id", sa.Uuid(), nullable=False),
        sa.Column("photo_url", sa.Text(), nullable=True),
        sa.Column("website", sa.Text(), nullable=True),
        sa.Column("is_default", sa.Boolean(), server_default="false", nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["pen_name_id"], ["pen_names.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("pen_name_id"),
    )
    op.create_index("ix_pen_name_profiles_org_id", "pen_name_profiles", ["org_id"])
    op.create_index(
        "uq_pen_name_profiles_one_default_per_org",
        "pen_name_profiles",
        ["org_id"],
        unique=True,
        postgresql_where=sa.text("is_default AND deleted_at IS NULL"),
    )

    op.create_table(
        "project_tags",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("project_id", sa.Uuid(), nullable=False),
        sa.Column("tag", sa.String(length=50), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("deleted_at", sa.DateTime(timezone=True), nullable=True),
        sa.ForeignKeyConstraint(["org_id"], ["organizations.id"], ondelete="CASCADE"),
        sa.ForeignKeyConstraint(["project_id"], ["projects.id"], ondelete="CASCADE"),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("project_id", "tag", name="uq_project_tags_project_tag"),
    )
    op.create_index("ix_project_tags_org_id", "project_tags", ["org_id"])
    op.create_index("ix_project_tags_project_id", "project_tags", ["project_id"])
    op.create_index("ix_project_tags_org_tag", "project_tags", ["org_id", "tag"])


def downgrade() -> None:
    op.drop_index("ix_project_tags_org_tag", table_name="project_tags")
    op.drop_index("ix_project_tags_project_id", table_name="project_tags")
    op.drop_index("ix_project_tags_org_id", table_name="project_tags")
    op.drop_table("project_tags")

    op.drop_index("uq_pen_name_profiles_one_default_per_org", table_name="pen_name_profiles")
    op.drop_index("ix_pen_name_profiles_org_id", table_name="pen_name_profiles")
    op.drop_table("pen_name_profiles")
