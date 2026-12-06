"""P-03 (T-014): the ISBN tab talks to real routes.

The UI called ``/publishing/isbns*``, which did not exist (and kept ISBNs in
React state that vanished on reload). These tests drive the routes the UI now
calls, as two real orgs.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.project import Book, Project, ProjectType
from app.modules.publishing_ops.models import ISBNRecord

PUB = "/api/v1/publishing"
VALID = "9780306406157"  # checksum-valid ISBN-13
VALID_2 = "978-1-86197-876-9"

pytestmark = pytest.mark.asyncio


async def _seed_book(db: AsyncSession, org_id: uuid.UUID, title: str = "Book One") -> Book:
    project = Project(id=uuid.uuid4(), org_id=org_id, title="P", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title=title)
    db.add(book)
    await db.commit()
    return book


async def _viewer_headers(db: AsyncSession, org_id: uuid.UUID) -> dict[str, str]:
    from app.core.security import create_access_token, hash_password
    from app.models.user import User, UserSession

    user = User(
        id=uuid.uuid4(),
        org_id=org_id,
        email=f"viewer-{uuid.uuid4().hex[:6]}@example.test",
        password_hash=hash_password("not-a-real-password"),
        name="Viewer",
        role="viewer",
        is_active=True,
    )
    db.add(user)
    await db.flush()
    login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=1))
    db.add(login)
    await db.commit()
    token = create_access_token({"sub": str(user.id), "org_id": str(org_id), "role": "viewer", "sid": str(login.id)})
    return {"Authorization": f"Bearer {token}"}


async def test_isbn_lifecycle_through_the_routes(client: AsyncClient, db_session: AsyncSession, org_a):
    book = await _seed_book(db_session, org_a.org_id)

    created = await client.post(f"{PUB}/isbns", json={"isbn": VALID, "format": "print"}, headers=org_a.headers)
    assert created.status_code == 201, created.text
    isbn = created.json()
    assert isbn["isbn"] == VALID and isbn["status"] == "available" and isbn["book_id"] is None

    listed = await client.get(f"{PUB}/isbns", headers=org_a.headers)
    assert [i["id"] for i in listed.json()] == [isbn["id"]]

    assigned = await client.patch(f"{PUB}/isbns/{isbn['id']}", json={"book_id": str(book.id)}, headers=org_a.headers)
    assert assigned.status_code == 200
    assert assigned.json()["status"] == "assigned"
    assert assigned.json()["book_title"] == "Book One"

    unassigned = await client.patch(f"{PUB}/isbns/{isbn['id']}", json={"book_id": None}, headers=org_a.headers)
    assert unassigned.json()["status"] == "available" and unassigned.json()["book_id"] is None

    retired = await client.patch(f"{PUB}/isbns/{isbn['id']}", json={"status": "retired"}, headers=org_a.headers)
    assert retired.json()["status"] == "retired"
    blocked = await client.patch(f"{PUB}/isbns/{isbn['id']}", json={"book_id": str(book.id)}, headers=org_a.headers)
    assert blocked.status_code == 409

    barcode = await client.get(f"{PUB}/isbns/{isbn['id']}/barcode", headers=org_a.headers)
    assert barcode.status_code == 200
    assert barcode.headers["content-type"] == "image/png"
    assert barcode.content[:8] == b"\x89PNG\r\n\x1a\n"

    deleted = await client.delete(f"{PUB}/isbns/{isbn['id']}", headers=org_a.headers)
    assert deleted.status_code == 204
    assert (await client.get(f"{PUB}/isbns", headers=org_a.headers)).json() == []


async def test_isbn_checksum_and_duplicates(client: AsyncClient, org_a, org_b):
    bad = await client.post(f"{PUB}/isbns", json={"isbn": "9780306406158"}, headers=org_a.headers)
    assert bad.status_code == 422
    short = await client.post(f"{PUB}/isbns", json={"isbn": "12345"}, headers=org_a.headers)
    assert short.status_code == 422

    hyphenated = await client.post(f"{PUB}/isbns", json={"isbn": VALID_2}, headers=org_a.headers)
    assert hyphenated.status_code == 201
    assert hyphenated.json()["isbn"] == "9781861978769"

    first = await client.post(f"{PUB}/isbns", json={"isbn": VALID}, headers=org_a.headers)
    assert first.status_code == 201
    dup = await client.post(f"{PUB}/isbns", json={"isbn": VALID}, headers=org_a.headers)
    assert dup.status_code == 409
    # Unique per organization: org B is not told org A holds it, nor blocked.
    other = await client.post(f"{PUB}/isbns", json={"isbn": VALID}, headers=org_b.headers)
    assert other.status_code == 201


async def test_org_b_cannot_see_or_touch_org_a_isbns(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    book_a = await _seed_book(db_session, org_a.org_id)
    created = await client.post(f"{PUB}/isbns", json={"isbn": VALID}, headers=org_a.headers)
    isbn_id = created.json()["id"]

    assert (await client.get(f"{PUB}/isbns", headers=org_b.headers)).json() == []
    for method, path, body in [
        ("PATCH", f"{PUB}/isbns/{isbn_id}", {"status": "retired"}),
        ("DELETE", f"{PUB}/isbns/{isbn_id}", None),
        ("GET", f"{PUB}/isbns/{isbn_id}/barcode", None),
    ]:
        resp = await client.request(method, path, json=body, headers=org_b.headers)
        assert resp.status_code == 404, (method, path, resp.status_code)

    # Org B cannot assign its ISBN to org A's book either.
    mine = await client.post(f"{PUB}/isbns", json={"isbn": VALID_2}, headers=org_b.headers)
    resp = await client.patch(
        f"{PUB}/isbns/{mine.json()['id']}", json={"book_id": str(book_a.id)}, headers=org_b.headers
    )
    assert resp.status_code == 404
    create_on_a = await client.post(
        f"{PUB}/isbns", json={"isbn": "9780131103627", "book_id": str(book_a.id)}, headers=org_b.headers
    )
    assert create_on_a.status_code == 404

    from app.core.tenant import tenant_bypass

    with tenant_bypass("pytest: verify the row survived"):
        row = (
            await db_session.execute(
                select(ISBNRecord).where(ISBNRecord.id == uuid.UUID(isbn_id)).execution_options(populate_existing=True)
            )
        ).scalar_one()
    assert row.deleted_at is None and row.status == "available"


async def test_viewer_can_list_but_not_change_isbns(client: AsyncClient, db_session: AsyncSession, org_a):
    viewer = await _viewer_headers(db_session, org_a.org_id)
    assert (await client.get(f"{PUB}/isbns", headers=viewer)).status_code == 200
    assert (await client.post(f"{PUB}/isbns", json={"isbn": VALID}, headers=viewer)).status_code == 403
