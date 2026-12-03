"""Failed-login tracking on users; retire API keys that can never authenticate (P-01).

Schema
------
* ``users.failed_login_count`` — consecutive failed sign-ins since the last
  successful one (reset to 0 on success).
* ``users.last_failed_login_at`` — when the latest failure happened.

Each failure is also appended to ``platform_audit_log`` as
``auth.login_failed``; these two columns are the cheap per-user summary.

Data
----
API keys used to be minted by two implementations. The settings one stored a
**bcrypt** hash, which cannot be looked up by key, so those keys could never
authenticate anything. The users one stored SHA-256 of a raw key without the
``spf_`` prefix that API-key authentication now requires. No request has ever
been authenticated by an API key (get_current_user only accepted JWTs), so
both kinds are dead credentials: they are marked inactive and soft-deleted
here, and owners create new ``spf_`` keys from Settings -> API keys.

``downgrade()`` drops the two columns. It does not reactivate the retired
keys: they could not authenticate before this migration either.

Revision ID: 027_slot_01
Revises: 026_parallel_build_baseline
Create Date: 2026-09-13
"""

import sqlalchemy as sa
from alembic import op

revision = "027_slot_01"
down_revision = "026_parallel_build_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column(
        "users",
        sa.Column("failed_login_count", sa.Integer(), server_default=sa.text("0"), nullable=False),
    )
    op.add_column(
        "users",
        sa.Column("last_failed_login_at", sa.DateTime(timezone=True), nullable=True),
    )
    op.execute(
        sa.text(
            "UPDATE api_keys SET is_active = false, deleted_at = COALESCE(deleted_at, now()) "
            "WHERE key_hash LIKE '$2%' OR prefix NOT LIKE 'spf\\_%' ESCAPE '\\'"
        )
    )


def downgrade() -> None:
    op.drop_column("users", "last_failed_login_at")
    op.drop_column("users", "failed_login_count")
