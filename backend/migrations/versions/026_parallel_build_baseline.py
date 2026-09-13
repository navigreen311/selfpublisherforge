"""Anchor revision for the parallel build. Schema no-op.

This migration changes nothing. It exists so that every package in the
parallel run has one agreed revision to build on.

The alternative is what the April backlog did: twelve branches each ran
`alembic revision` against whatever head they saw, and ended up claiming 021,
022, 023, 023, 024, 024, 025, 027, 028 and 029 between them. Two branches
picking the same `down_revision` is not a text conflict — git merges both
files cleanly — it is two alembic heads, and `alembic upgrade head` then
fails with "Multiple head revisions are present". That is a merge-time
discovery, on someone else's branch, after review.

So the chain past this point is pre-allocated: `027_slot_01` through
`032_slot_06` already exist, already have their `down_revision` set, and are
assigned to packages by the coordinator in PARALLEL_BUILD.md. A package fills
in the body of the slot it was given. It does not run `alembic revision`.

Revision ID: 026_parallel_build_baseline
Revises: 025_dictation_system_commands
Create Date: 2026-09-13
"""

revision = "026_parallel_build_baseline"
down_revision = "025_dictation_system_commands"
branch_labels = None
depends_on = None


def upgrade() -> None:
    """Intentionally empty — this revision is an anchor, not a change."""


def downgrade() -> None:
    """Intentionally empty."""
