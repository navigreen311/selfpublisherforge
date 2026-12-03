"""FX-02: publishing_ops by-id endpoints are scoped to the caller's org.

Each test seeds a row in org A, then:
  * org B's owner gets 404 (not 403: existence must not leak) and the row is
    unchanged in the database;
  * org A's owner still succeeds.

Uses the real two-org fixtures from tests/conftest.py (`org_a`, `org_b`),
which issue genuine bearer tokens, so the app's own auth dependency runs.
"""

from __future__ import annotations

import uuid
from unittest.mock import MagicMock, patch

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Book, Project, ProjectType
from app.models.publishing import (
    Listing,
    ListingStatus,
    PublishingAccount,
    PublishingAccountStatus,
    PublishingPlatform,
)

PUB = "/api/v1/publishing"
BOOKS = "/api/v1/books"

# Tenant guard (D-6): these tests call services and query the DB directly, with
# no request to set an org context; they pass explicit org ids and test the
# services' own filters, so the test body runs inside an explicit bypass.
pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("tenant_bypass")]


async def _seed_book(db: AsyncSession, org_id: uuid.UUID, *, kindle_price: float = 4.99) -> Book:
    project = Project(id=uuid.uuid4(), org_id=org_id, title="A's project", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(
        id=uuid.uuid4(),
        project_id=project.id,
        title="A's book",
        metadata_={"title": "A's book", "pricing": {"kindle_price": kindle_price}},
    )
    db.add(book)
    await db.flush()
    await db.commit()
    return book


async def _seed_account(db: AsyncSession, org_id: uuid.UUID) -> PublishingAccount:
    account = PublishingAccount(
        id=uuid.uuid4(),
        org_id=org_id,
        platform=PublishingPlatform.KDP,
        credentials_encrypted="A's KDP",
        status=PublishingAccountStatus.ACTIVE,
    )
    db.add(account)
    await db.flush()
    await db.commit()
    return account


async def _reload(db: AsyncSession, model, row_id):
    db.expire_all()
    return (await db.execute(select(model).where(model.id == row_id))).scalar_one()


# ---------------------------------------------------------------------------
# Publishing accounts
# ---------------------------------------------------------------------------


async def test_delete_account_other_org_gets_404_and_row_survives(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    account = await _seed_account(db_session, org_a.org_id)

    resp = await client.delete(f"{PUB}/accounts/{account.id}", headers=org_b.headers)
    assert resp.status_code == 404

    row = await _reload(db_session, PublishingAccount, account.id)
    assert row.deleted_at is None


async def test_delete_account_own_org_succeeds(client: AsyncClient, db_session: AsyncSession, org_a):
    account = await _seed_account(db_session, org_a.org_id)

    resp = await client.delete(f"{PUB}/accounts/{account.id}", headers=org_a.headers)
    assert resp.status_code == 204

    row = await _reload(db_session, PublishingAccount, account.id)
    assert row.deleted_at is not None


# ---------------------------------------------------------------------------
# Book metadata
# ---------------------------------------------------------------------------


async def test_metadata_other_org_gets_404_and_book_unchanged(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    book = await _seed_book(db_session, org_a.org_id)

    resp = await client.get(f"{BOOKS}/{book.id}/metadata", headers=org_b.headers)
    assert resp.status_code == 404

    resp = await client.patch(f"{BOOKS}/{book.id}/metadata", json={"title": "hijacked"}, headers=org_b.headers)
    assert resp.status_code == 404

    row = await _reload(db_session, Book, book.id)
    assert row.title == "A's book"
    assert row.metadata_["title"] == "A's book"


async def test_metadata_own_org_succeeds(client: AsyncClient, db_session: AsyncSession, org_a):
    book = await _seed_book(db_session, org_a.org_id)

    resp = await client.get(f"{BOOKS}/{book.id}/metadata", headers=org_a.headers)
    assert resp.status_code == 200
    assert resp.json()["title"] == "A's book"

    resp = await client.patch(f"{BOOKS}/{book.id}/metadata", json={"title": "Renamed"}, headers=org_a.headers)
    assert resp.status_code == 200
    assert resp.json()["title"] == "Renamed"


# ---------------------------------------------------------------------------
# Pricing
# ---------------------------------------------------------------------------


async def test_pricing_other_org_gets_404_and_price_unchanged(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    book = await _seed_book(db_session, org_a.org_id, kindle_price=4.99)

    resp = await client.get(f"{PUB}/pricing/{book.id}", headers=org_b.headers)
    assert resp.status_code == 404

    resp = await client.patch(f"{PUB}/pricing/{book.id}", json={"kindle_price": 0.99}, headers=org_b.headers)
    assert resp.status_code == 404

    row = await _reload(db_session, Book, book.id)
    assert row.metadata_["pricing"]["kindle_price"] == 4.99


async def test_pricing_own_org_succeeds(client: AsyncClient, db_session: AsyncSession, org_a):
    book = await _seed_book(db_session, org_a.org_id, kindle_price=4.99)

    resp = await client.get(f"{PUB}/pricing/{book.id}", headers=org_a.headers)
    assert resp.status_code == 200
    assert resp.json()["kindle_price"] == 4.99

    resp = await client.patch(f"{PUB}/pricing/{book.id}", json={"kindle_price": 5.99}, headers=org_a.headers)
    assert resp.status_code == 200
    assert resp.json()["kindle_price"] == 5.99


# ---------------------------------------------------------------------------
# Listing sync
# ---------------------------------------------------------------------------


async def _seed_listing(db: AsyncSession, org_id: uuid.UUID) -> Listing:
    book = await _seed_book(db, org_id)
    account = await _seed_account(db, org_id)
    listing = Listing(
        id=uuid.uuid4(),
        book_id=book.id,
        publishing_account_id=account.id,
        status=ListingStatus.DRAFT,
        listing_data={"platform": "kdp"},
    )
    db.add(listing)
    await db.flush()
    await db.commit()
    return listing


async def test_sync_listing_other_org_gets_404_and_listing_unchanged(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    listing = await _seed_listing(db_session, org_a.org_id)

    with patch("app.modules.publishing_ops.service.celery_sync_listing") as celery:
        celery.delay.side_effect = ConnectionError("no broker")  # would force the inline write
        resp = await client.post(f"{PUB}/listings/{listing.id}/sync", headers=org_b.headers)
        assert resp.status_code == 404
        celery.delay.assert_not_called()

    row = await _reload(db_session, Listing, listing.id)
    assert row.status == ListingStatus.DRAFT
    assert row.last_synced is None


async def test_sync_listing_own_org_succeeds(client: AsyncClient, db_session: AsyncSession, org_a):
    listing = await _seed_listing(db_session, org_a.org_id)

    with patch("app.modules.publishing_ops.service.celery_sync_listing") as celery:
        celery.delay.return_value = MagicMock(id="task-1")
        resp = await client.post(f"{PUB}/listings/{listing.id}/sync", headers=org_a.headers)

    assert resp.status_code == 200
    assert resp.json()["status"] == "sync_queued"
