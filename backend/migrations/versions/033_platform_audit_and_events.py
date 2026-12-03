"""Platform audit log (append-only, hash-chained) and event outbox (P-00).

Fills migration slot 07 for the platform-sprint coordinator package.

* ``platform_audit_log`` -- one global hash chain (``seq``, ``prev_hash``,
  ``hash``). A trigger rejects UPDATE, DELETE and TRUNCATE, so the table is
  append-only for every role that does not own it enough to drop the trigger.
  ``org_id`` and ``actor_user_id`` have no foreign key on purpose: the audit
  trail must survive the deletion of the org or user it describes.
* ``platform_events`` -- transactional outbox written by
  ``app.core.events.emit_event``; P-06 delivers from it.

Revision ID: 033_slot_07
Revises: 032_slot_06
Create Date: 2026-12-03
"""

import sqlalchemy as sa
from alembic import op
from sqlalchemy.dialects import postgresql

revision = "033_slot_07"
down_revision = "032_slot_06"
branch_labels = None
depends_on = None


_BLOCK_FN = """
CREATE OR REPLACE FUNCTION platform_audit_log_block_mutation() RETURNS trigger AS $$
BEGIN
    RAISE EXCEPTION 'platform_audit_log is append-only (% refused)', TG_OP
        USING ERRCODE = 'insufficient_privilege';
END;
$$ LANGUAGE plpgsql;
"""


def upgrade() -> None:
    op.create_table(
        "platform_audit_log",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("seq", sa.BigInteger(), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=True),
        sa.Column("actor_user_id", sa.Uuid(), nullable=True),
        sa.Column("action", sa.String(length=100), nullable=False),
        sa.Column("target_type", sa.String(length=100), nullable=True),
        sa.Column("target_id", sa.String(length=255), nullable=True),
        sa.Column("metadata", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("ip", sa.String(length=64), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("prev_hash", sa.String(length=64), nullable=True),
        sa.Column("hash", sa.String(length=64), nullable=False),
        sa.PrimaryKeyConstraint("id"),
        sa.UniqueConstraint("seq"),
        sa.UniqueConstraint("hash"),
    )
    op.create_index("ix_platform_audit_log_org_id", "platform_audit_log", ["org_id"])
    op.create_index("ix_platform_audit_log_actor_user_id", "platform_audit_log", ["actor_user_id"])
    op.create_index("ix_platform_audit_log_action", "platform_audit_log", ["action"])
    op.create_index("ix_platform_audit_log_org_created", "platform_audit_log", ["org_id", "created_at"])

    op.execute(_BLOCK_FN)
    op.execute(
        "CREATE TRIGGER platform_audit_log_no_update_delete "
        "BEFORE UPDATE OR DELETE ON platform_audit_log "
        "FOR EACH ROW EXECUTE FUNCTION platform_audit_log_block_mutation()"
    )
    op.execute(
        "CREATE TRIGGER platform_audit_log_no_truncate "
        "BEFORE TRUNCATE ON platform_audit_log "
        "FOR EACH STATEMENT EXECUTE FUNCTION platform_audit_log_block_mutation()"
    )

    op.create_table(
        "platform_events",
        sa.Column("id", sa.Uuid(), server_default=sa.text("gen_random_uuid()"), nullable=False),
        sa.Column("org_id", sa.Uuid(), nullable=False),
        sa.Column("event_type", sa.String(length=100), nullable=False),
        sa.Column("payload", postgresql.JSONB(astext_type=sa.Text()), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), server_default=sa.text("now()"), nullable=False),
        sa.Column("dispatched_at", sa.DateTime(timezone=True), nullable=True),
        sa.PrimaryKeyConstraint("id"),
    )
    op.create_index("ix_platform_events_org_id", "platform_events", ["org_id"])
    op.create_index("ix_platform_events_event_type", "platform_events", ["event_type"])
    op.create_index("ix_platform_events_pending", "platform_events", ["dispatched_at", "created_at"])


def downgrade() -> None:
    op.drop_index("ix_platform_events_pending", table_name="platform_events")
    op.drop_index("ix_platform_events_event_type", table_name="platform_events")
    op.drop_index("ix_platform_events_org_id", table_name="platform_events")
    op.drop_table("platform_events")

    # Dropping the table drops its triggers; the function goes after.
    op.drop_index("ix_platform_audit_log_org_created", table_name="platform_audit_log")
    op.drop_index("ix_platform_audit_log_action", table_name="platform_audit_log")
    op.drop_index("ix_platform_audit_log_actor_user_id", table_name="platform_audit_log")
    op.drop_index("ix_platform_audit_log_org_id", table_name="platform_audit_log")
    op.drop_table("platform_audit_log")
    op.execute("DROP FUNCTION IF EXISTS platform_audit_log_block_mutation()")
