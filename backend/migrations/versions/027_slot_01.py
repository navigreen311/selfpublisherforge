"""Reserved migration slot 01 — unclaimed.

Empty until a package claims it. Claiming is recorded in PARALLEL_BUILD.md by
the coordinator, so that two packages cannot take the same slot.

To use it: write your DDL in `upgrade()` and its exact inverse in
`downgrade()`. Do not change `revision` or `down_revision`, and do not add a
migration of your own — those two lines are what keep the chain linear and
single-headed while several packages build at once. Renaming this file is
fine; alembic identifies a revision by the `revision` string, not the
filename.

CI runs `upgrade head` then `downgrade base` then `upgrade head` again, so a
`downgrade()` that does not actually reverse `upgrade()` fails the build.
Leaving this slot empty is also fine — an unclaimed slot is a no-op.

Revision ID: 027_slot_01
Revises: 026_parallel_build_baseline
Create Date: 2026-09-13
"""

revision = "027_slot_01"
down_revision = "026_parallel_build_baseline"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Unclaimed slot — no schema change."""


def downgrade() -> None:
    """Unclaimed slot — no schema change."""
