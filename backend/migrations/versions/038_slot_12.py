"""Reserved migration slot 12 — assigned to P-09 (platform sprint).

Empty until its package fills it. Assignments are recorded in PARALLEL_BUILD.md
by the coordinator, so that two packages cannot take the same slot.

To use it: write your DDL in `upgrade()` and its exact inverse in
`downgrade()`. Do not change `revision` or `down_revision`, and do not add a
migration of your own — those two lines are what keep the chain linear and
single-headed while several packages build at once. Renaming this file is
fine; alembic identifies a revision by the `revision` string, not the
filename.

CI runs `upgrade head` then `downgrade base` then `upgrade head` again, so a
`downgrade()` that does not actually reverse `upgrade()` fails the build.
Leaving this slot empty is also fine — an unclaimed slot is a no-op.

Revision ID: 038_slot_12
Revises: 037_slot_11
Create Date: 2026-12-03
"""

revision = "038_slot_12"
down_revision = "037_slot_11"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Unclaimed slot — no schema change."""


def downgrade() -> None:
    """Unclaimed slot — no schema change."""
