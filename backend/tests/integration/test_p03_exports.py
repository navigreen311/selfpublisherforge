"""P-03 (T-013): exports that finish, honestly.

Before P-03 the Celery export tasks uploaded the file and returned
"completed" without touching ExportJob (it stayed "processing" forever), the
broker-down fallback stored nothing and returned an invented
``/exports/<uuid>.epub`` link, and a broker-down listing sync set ``live``.

These tests run the real routes and services on real rows (two orgs), with
Celery eager and an in-memory export storage standing in for S3.
"""

from __future__ import annotations

import uuid
from unittest.mock import patch

import pytest
from httpx import AsyncClient
from kombu.exceptions import OperationalError
from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.platform import PlatformAuditLog, PlatformEvent
from app.models.project import Book, Project, ProjectType
from app.models.publishing import (
    Listing,
    ListingStatus,
    PublishingAccount,
    PublishingAccountStatus,
    PublishingPlatform,
)
from app.modules.publishing_ops import storage as export_storage
from app.modules.publishing_ops.models import ExportJob
from app.modules.publishing_ops.storage import ExportStorageError
from tests.conftest import TestingSessionLocal

PUB = "/api/v1/publishing"

pytestmark = pytest.mark.asyncio


class FakeExportStorage:
    """In-memory stand-in for the S3 export bucket."""

    def __init__(self, *, fail: bool = False) -> None:
        self.fail = fail
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.puts: list[str] = []
        self.attempts = 0

    def put(self, key: str, data: bytes, content_type: str) -> None:
        self.attempts += 1
        if self.fail:
            raise ExportStorageError("bucket unreachable")
        self.puts.append(key)
        self.objects[key] = (data, content_type)

    def download_url(self, key: str, filename: str, expires_in: int = 900) -> str:
        assert key in self.objects, "signed a link to an object that was never stored"
        return f"https://signed.example/{key}?filename={filename}&expires={expires_in}"


@pytest.fixture
def fake_storage():
    storage = FakeExportStorage()
    export_storage.set_export_storage(storage)
    yield storage
    export_storage.set_export_storage(None)


@pytest.fixture
def task_db(monkeypatch):
    """Point the Celery task's session maker at the test database."""
    monkeypatch.setattr("app.tasks.publishing_ops._session_factory", lambda: TestingSessionLocal)


async def _seed_book(db: AsyncSession, org_id: uuid.UUID, title: str = "The Long Road") -> Book:
    project = Project(id=uuid.uuid4(), org_id=org_id, title="Project", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title=title, metadata_={"authors": ["A. Writer"]})
    db.add(book)
    await db.commit()
    return book


def _payload(book_id: uuid.UUID, text: str = "It was a dark and stormy night.") -> dict:
    return {
        "book_id": str(book_id),
        "format": "epub",
        "chapters": [{"title": "Chapter 1", "content": text, "order": 1}],
    }


async def _jobs(db: AsyncSession, org_id: uuid.UUID) -> list[ExportJob]:
    stmt = select(ExportJob).where(ExportJob.org_id == org_id).execution_options(populate_existing=True)
    return list((await db.execute(stmt)).scalars().all())


async def _events(db: AsyncSession, org_id: uuid.UUID, event_type: str) -> list[PlatformEvent]:
    stmt = select(PlatformEvent).where(PlatformEvent.org_id == org_id, PlatformEvent.event_type == event_type)
    return list((await db.execute(stmt)).scalars().all())


# ---------------------------------------------------------------------------
# Celery path (eager)
# ---------------------------------------------------------------------------


async def test_export_task_completes_job_with_key_and_is_downloadable(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b, celery_eager, fake_storage, task_db, tenant_bypass
):
    book = await _seed_book(db_session, org_a.org_id)

    resp = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["status"] == "completed"

    [job] = await _jobs(db_session, org_a.org_id)
    assert job.status == "completed"
    assert job.error is None
    assert job.started_at is not None and job.completed_at is not None
    assert job.storage_key.startswith(f"exports/{org_a.org_id}/{book.id}/epub/")
    assert job.storage_key.endswith(".epub")
    data, content_type = fake_storage.objects[job.storage_key]
    assert data[:2] == b"PK"  # an EPUB is a zip
    assert content_type == "application/epub+zip"
    assert job.file_size_bytes == len(data)
    assert job.file_url == f"/api/v1/publishing/exports/{job.id}/download"

    dl = await client.get(f"{PUB}/exports/{job.id}/download", headers=org_a.headers)
    assert dl.status_code == 200
    assert dl.json()["download_url"].startswith(f"https://signed.example/{job.storage_key}")
    assert dl.json()["filename"] == "The_Long_Road.epub"

    other = await client.get(f"{PUB}/exports/{job.id}/download", headers=org_b.headers)
    assert other.status_code == 404

    [event] = await _events(db_session, org_a.org_id, "publishing.export.completed")
    assert event.payload["export_id"] == str(job.id)


async def test_render_failure_sets_failed_with_error_and_no_download(
    client: AsyncClient, db_session: AsyncSession, org_a, celery_eager, fake_storage, task_db, tenant_bypass
):
    book = await _seed_book(db_session, org_a.org_id)

    with patch(
        "app.modules.publishing_ops.export_runner.render_export",
        side_effect=ValueError("chapter 3 has no content"),
    ):
        resp = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert resp.status_code == 201
    assert resp.json()["status"] == "failed"

    [job] = await _jobs(db_session, org_a.org_id)
    assert job.status == "failed"
    assert "chapter 3 has no content" in job.error
    assert job.completed_at is not None
    assert job.storage_key is None and job.file_url is None
    assert fake_storage.puts == []
    assert (await client.get(f"{PUB}/exports/{job.id}/download", headers=org_a.headers)).status_code == 404
    assert await _events(db_session, org_a.org_id, "publishing.export.completed") == []


async def test_storage_failure_on_last_attempt_sets_failed(
    db_session: AsyncSession, org_a, fake_storage, task_db, tenant_bypass
):
    from app.tasks.publishing_ops import task_finalize_export

    book = await _seed_book(db_session, org_a.org_id)
    job = ExportJob(org_id=org_a.org_id, book_id=book.id, format="epub", status="processing")
    db_session.add(job)
    await db_session.commit()
    fake_storage.fail = True

    from app.modules.publishing_ops.export_runner import build_export_payload

    payload = build_export_payload(
        fmt="epub",
        book_id=book.id,
        chapters=[{"title": "One", "content": "Text", "order": 1}],
        title="T",
        authors=None,
        language="en",
        style_settings=None,
        include_toc=True,
        include_cover=False,
        cover_image_url=None,
        trim_size="6x9",
        isbn=None,
        include_isbn_barcode=False,
    )
    kwargs = {"export_id": str(job.id), "org_id": str(org_a.org_id), "payload": payload}

    # A storage outage is retried (max_retries=3) before it is reported as
    # final. Celery's eager apply() runs the retries inline, so one call makes
    # every attempt; the last one marks the job failed.
    result = task_finalize_export.apply(kwargs=kwargs, retries=0).get()
    assert result["status"] == "failed"
    assert fake_storage.attempts == 4

    [row] = await _jobs(db_session, org_a.org_id)
    assert row.status == "failed"
    assert "bucket unreachable" in row.error
    assert row.storage_key is None


async def test_rerun_is_idempotent(
    client: AsyncClient, db_session: AsyncSession, org_a, celery_eager, fake_storage, task_db, tenant_bypass
):
    from app.tasks.publishing_ops import task_finalize_export

    book = await _seed_book(db_session, org_a.org_id)

    with patch.object(task_finalize_export, "delay", wraps=task_finalize_export.delay) as spy:
        first = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    sent = spy.call_args.kwargs
    second = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert first.json()["id"] == second.json()["id"]
    assert "already completed" in second.json()["message"]

    jobs = await _jobs(db_session, org_a.org_id)
    assert len(jobs) == 1
    assert len(fake_storage.puts) == 1

    # Redelivering the same message for the completed job renders and stores nothing new.
    with patch("app.modules.publishing_ops.export_runner.render_export") as render:
        result = task_finalize_export.delay(**sent).get()
        render.assert_not_called()
    assert result["status"] == "completed"
    assert len(fake_storage.puts) == 1

    # Different input -> a different job and key.
    third = await client.post(f"{PUB}/export/epub", json=_payload(book.id, "New text."), headers=org_a.headers)
    assert third.json()["id"] != first.json()["id"]
    assert len({k for k in fake_storage.puts}) == 2


async def test_failed_job_is_rerun_in_place(
    client: AsyncClient, db_session: AsyncSession, org_a, celery_eager, fake_storage, task_db, tenant_bypass
):
    book = await _seed_book(db_session, org_a.org_id)
    with patch("app.modules.publishing_ops.export_runner.render_export", side_effect=ValueError("boom")):
        failed = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert failed.json()["status"] == "failed"

    retried = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert retried.json()["id"] == failed.json()["id"]
    assert retried.json()["status"] == "completed"
    [job] = await _jobs(db_session, org_a.org_id)
    assert job.status == "completed" and job.error is None


async def test_export_of_other_orgs_book_is_404(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b, celery_eager, fake_storage, task_db, tenant_bypass
):
    book = await _seed_book(db_session, org_a.org_id)
    resp = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_b.headers)
    assert resp.status_code == 404
    assert await _jobs(db_session, org_b.org_id) == []
    assert fake_storage.puts == []


# ---------------------------------------------------------------------------
# Broker unreachable: the in-request fallback
# ---------------------------------------------------------------------------


async def test_broker_down_fallback_stores_real_bytes(
    client: AsyncClient, db_session: AsyncSession, org_a, fake_storage, tenant_bypass
):
    book = await _seed_book(db_session, org_a.org_id)
    with patch("app.modules.publishing_ops.service.task_finalize_export") as task:
        task.delay.side_effect = OperationalError("Error 111 connecting to redis")
        resp = await client.post(f"{PUB}/export/pdf", json=_payload(book.id), headers=org_a.headers)
    assert resp.status_code == 201
    body = resp.json()
    assert body["status"] == "completed"
    assert not body["file_url"].startswith("/exports/")

    [job] = await _jobs(db_session, org_a.org_id)
    data, content_type = fake_storage.objects[job.storage_key]
    assert data[:4] == b"%PDF"
    assert content_type == "application/pdf"
    assert job.file_size_bytes == len(data)
    dl = await client.get(f"{PUB}/exports/{job.id}/download", headers=org_a.headers)
    assert dl.status_code == 200


async def test_broker_down_fallback_never_invents_a_link(
    client: AsyncClient, db_session: AsyncSession, org_a, fake_storage, tenant_bypass
):
    book = await _seed_book(db_session, org_a.org_id)
    fake_storage.fail = True
    with patch("app.modules.publishing_ops.service.task_finalize_export") as task:
        task.delay.side_effect = OperationalError("Error 111 connecting to redis")
        resp = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    body = resp.json()
    assert body["status"] == "failed"
    assert body["file_url"] is None
    assert "bucket unreachable" in body["error"]
    [job] = await _jobs(db_session, org_a.org_id)
    assert job.status == "failed" and job.file_url is None and job.storage_key is None


# ---------------------------------------------------------------------------
# Listing sync: broker down -> sync_pending, never live
# ---------------------------------------------------------------------------


async def _seed_listing(db: AsyncSession, org_id: uuid.UUID) -> Listing:
    book = await _seed_book(db, org_id)
    account = PublishingAccount(
        id=uuid.uuid4(),
        org_id=org_id,
        platform=PublishingPlatform.KDP,
        credentials_encrypted="KDP",
        status=PublishingAccountStatus.ACTIVE,
    )
    db.add(account)
    await db.flush()
    listing = Listing(
        id=uuid.uuid4(),
        book_id=book.id,
        publishing_account_id=account.id,
        status=ListingStatus.DRAFT,
        listing_data={"platform": "kdp", "title": "The Long Road"},
    )
    db.add(listing)
    await db.commit()
    return listing


async def test_broker_down_listing_sync_is_sync_pending_not_live(
    client: AsyncClient, db_session: AsyncSession, org_a, tenant_bypass
):
    listing = await _seed_listing(db_session, org_a.org_id)
    with patch("app.modules.publishing_ops.service.celery_sync_listing") as task:
        task.delay.side_effect = OperationalError("Error 111 connecting to redis")
        resp = await client.post(f"{PUB}/listings/{listing.id}/sync", headers=org_a.headers)
    assert resp.status_code == 200
    assert resp.json()["status"] == "sync_pending"

    row = (
        await db_session.execute(
            select(Listing).where(Listing.id == listing.id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.status == ListingStatus.PENDING
    assert row.status != ListingStatus.LIVE
    assert row.listing_data["last_sync_status"] == "sync_pending"
    assert row.listing_data["title"] == "The Long Road"
    [event] = await _events(db_session, org_a.org_id, "publishing.listing.status_changed")
    assert event.payload["old_status"] == "draft" and event.payload["new_status"] == "pending"


async def test_sync_task_marks_sync_pending(db_session: AsyncSession, org_a, celery_eager, task_db, tenant_bypass):
    from app.tasks.publishing_ops import task_sync_listing

    listing = await _seed_listing(db_session, org_a.org_id)
    result = task_sync_listing.delay(listing_id=str(listing.id), platform="kdp", org_id=str(org_a.org_id)).get()
    assert result["status"] == "sync_pending"
    row = (
        await db_session.execute(
            select(Listing).where(Listing.id == listing.id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    assert row.status == ListingStatus.PENDING
    assert row.listing_data["last_sync_status"] == "sync_pending"
    assert len(await _events(db_session, org_a.org_id, "publishing.listing.status_changed")) == 1


# ---------------------------------------------------------------------------
# Account connect / disconnect are audited
# ---------------------------------------------------------------------------


async def test_account_connect_and_disconnect_are_audited(
    client: AsyncClient, db_session: AsyncSession, org_a, tenant_bypass
):
    created = await client.post(
        f"{PUB}/accounts",
        json={"platform": "kdp", "account_name": "My KDP"},
        headers=org_a.headers,
    )
    assert created.status_code == 201
    account_id = created.json()["id"]
    deleted = await client.delete(f"{PUB}/accounts/{account_id}", headers=org_a.headers)
    assert deleted.status_code == 204

    rows = (
        (await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.target_id == account_id)))
        .scalars()
        .all()
    )
    assert [r.action for r in sorted(rows, key=lambda r: r.seq)] == [
        "publishing.account.connected",
        "publishing.account.disconnected",
    ]
    assert all(r.org_id == org_a.org_id and r.actor_user_id == org_a.user_id for r in rows)
    assert "My KDP" not in str([r.metadata_ for r in rows])  # the account name is not logged

    count = (await db_session.execute(select(func.count()).select_from(PlatformAuditLog))).scalar_one()
    assert count == 2


async def test_stuck_processing_job_can_be_run_again(
    client: AsyncClient, db_session: AsyncSession, org_a, celery_eager, fake_storage, task_db, tenant_bypass
):
    from datetime import UTC, datetime, timedelta

    book = await _seed_book(db_session, org_a.org_id)
    with patch("app.modules.publishing_ops.service.task_finalize_export") as task:
        task.delay.return_value.id = "lost-message"
        queued = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert queued.json()["status"] == "processing"  # queued; the message is then lost

    again = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert again.json()["id"] == queued.json()["id"]
    assert "already in progress" in again.json()["message"]

    [job] = await _jobs(db_session, org_a.org_id)
    job.created_at = datetime.now(UTC) - timedelta(hours=3)
    await db_session.commit()
    rerun = await client.post(f"{PUB}/export/epub", json=_payload(book.id), headers=org_a.headers)
    assert rerun.json()["id"] == queued.json()["id"]
    assert rerun.json()["status"] == "completed"
