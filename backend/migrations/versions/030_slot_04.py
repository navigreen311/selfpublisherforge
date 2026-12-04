"""Exports that finish; ISBNs unique per organization (P-03).

``export_jobs`` could only say "processing" forever: the Celery tasks uploaded
the file and returned without writing anything back. The job now records
where its bytes are and how it ended:

* ``storage_key``      -- object key of the generated file in export storage.
                          Deterministic (org, book, format, input fingerprint),
                          so re-running the same job overwrites, never duplicates.
* ``input_fingerprint`` -- SHA-256 of the export input; one live job per
                          (org, book, format, fingerprint).
* ``error``            -- why the job failed, when it did.
* ``celery_task_id``   -- the queued message that will run it.
* ``started_at`` / ``completed_at`` -- when work began and when it ended
                          (completed or failed).

``isbn_records.isbn`` was unique across every organization, so one org could
learn that another holds an ISBN (and block it) by trying to add it. It is
now unique per organization among live rows.

Revision ID: 030_slot_04
Revises: 029_slot_03
Create Date: 2026-09-13
"""

import sqlalchemy as sa
from alembic import op

revision = "030_slot_04"
down_revision = "029_slot_03"
branch_labels = None
depends_on = None


def upgrade() -> None:
    op.add_column("export_jobs", sa.Column("storage_key", sa.String(length=1000), nullable=True))
    op.add_column("export_jobs", sa.Column("input_fingerprint", sa.String(length=64), nullable=True))
    op.add_column("export_jobs", sa.Column("error", sa.Text(), nullable=True))
    op.add_column("export_jobs", sa.Column("celery_task_id", sa.String(length=255), nullable=True))
    op.add_column("export_jobs", sa.Column("started_at", sa.DateTime(timezone=True), nullable=True))
    op.add_column("export_jobs", sa.Column("completed_at", sa.DateTime(timezone=True), nullable=True))
    op.create_index(
        "uq_export_jobs_org_book_format_fingerprint",
        "export_jobs",
        ["org_id", "book_id", "format", "input_fingerprint"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL AND input_fingerprint IS NOT NULL"),
    )

    op.drop_constraint("isbn_records_isbn_key", "isbn_records", type_="unique")
    op.create_index(
        "uq_isbn_records_org_isbn",
        "isbn_records",
        ["org_id", "isbn"],
        unique=True,
        postgresql_where=sa.text("deleted_at IS NULL"),
    )


def downgrade() -> None:
    op.drop_index("uq_isbn_records_org_isbn", table_name="isbn_records")
    # Restoring the global constraint fails if two orgs now hold the same ISBN;
    # that is the data telling you the downgrade would lose information.
    op.create_unique_constraint("isbn_records_isbn_key", "isbn_records", ["isbn"])

    op.drop_index("uq_export_jobs_org_book_format_fingerprint", table_name="export_jobs")
    op.drop_column("export_jobs", "completed_at")
    op.drop_column("export_jobs", "started_at")
    op.drop_column("export_jobs", "celery_task_id")
    op.drop_column("export_jobs", "error")
    op.drop_column("export_jobs", "input_fingerprint")
    op.drop_column("export_jobs", "storage_key")
