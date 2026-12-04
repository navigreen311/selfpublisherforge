"""P-09 / T-029: deleting a book no longer leaves its auto-created project behind.

``POST /api/v1/books`` without a project creates one for the book. Deleting
that book used to leave an empty project on the projects list. Fails on main:
the project is still listed after the book is deleted (and
``on_book_deleted`` / ``mark_auto_created`` do not exist).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.tenant import tenant_bypass, tenant_context
from app.models.platform import PlatformAuditLog, PlatformEvent
from app.models.project import Book, BookFormat, BookStatus, Project, ProjectStatus, ProjectType
from app.modules.projects import service

PROJECTS = "/api/v1/projects"


async def _book_via_writing(client, tenant, title="Lonely Book") -> dict:
    resp = await client.post("/api/v1/books", json={"title": title}, headers=tenant.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _listed_ids(client, tenant) -> set[str]:
    resp = await client.get(f"{PROJECTS}/", headers=tenant.headers)
    assert resp.status_code == 200, resp.text
    return {p["id"] for p in resp.json()["projects"]}


async def _project_of_book(db_session, book_id: str) -> Project:
    with tenant_bypass("test: find the auto-created project"):
        book = (await db_session.execute(select(Book).where(Book.id == uuid.UUID(book_id)))).scalar_one()
        return (await db_session.execute(select(Project).where(Project.id == book.project_id))).scalar_one()


@pytest.mark.asyncio
async def test_deleting_the_only_book_removes_its_auto_created_project(client, db_session, org_a):
    book = await _book_via_writing(client, org_a)
    project = await _project_of_book(db_session, book["id"])
    pid = str(project.id)
    assert pid in await _listed_ids(client, org_a)

    assert (await client.delete(f"/api/v1/books/{book['id']}", headers=org_a.headers)).status_code == 200

    assert pid not in await _listed_ids(client, org_a)
    assert (await client.get(f"{PROJECTS}/{pid}", headers=org_a.headers)).status_code == 404
    with tenant_bypass("test: read row, audit, outbox"):
        await db_session.refresh(project)
        audit = (
            await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "project.deleted"))
        ).scalar_one()
        event = (
            await db_session.execute(select(PlatformEvent).where(PlatformEvent.event_type == "project.deleted"))
        ).scalar_one()
    assert project.deleted_at is not None  # soft
    assert audit.target_id == pid
    assert audit.metadata_["reason"] == "last_book_deleted"
    assert audit.actor_user_id is None  # system cleanup, not a user action
    assert event.payload == {"project_id": pid, "reason": "last_book_deleted", "via": "orphan_cleanup"}


@pytest.mark.asyncio
async def test_a_renamed_book_still_takes_its_project_with_it(client, db_session, org_a):
    book = await _book_via_writing(client, org_a, title="Working Title")
    await client.patch(f"/api/v1/manuscripts/{book['id']}", json={"title": "Final Title"}, headers=org_a.headers)
    project = await _project_of_book(db_session, book["id"])
    await client.delete(f"/api/v1/books/{book['id']}", headers=org_a.headers)
    assert str(project.id) not in await _listed_ids(client, org_a)


async def _project_row(db_session, org_id, *, title="Mine", created_at=None, settings=None) -> Project:
    project = Project(
        id=uuid.uuid4(),
        org_id=org_id,
        title=title,
        type=ProjectType.BOOK,
        status=ProjectStatus.DRAFT,
        settings=settings,
    )
    if created_at is not None:
        project.created_at = created_at
    db_session.add(project)
    await db_session.flush()
    return project


async def _book_row(db_session, project, *, title="Mine", deleted=False) -> Book:
    book = Book(
        id=uuid.uuid4(),
        project_id=project.id,
        title=title,
        format=BookFormat.EBOOK,
        status=BookStatus.DRAFT,
        deleted_at=datetime.now(UTC) if deleted else None,
    )
    db_session.add(book)
    await db_session.flush()
    return book


@pytest.mark.asyncio
async def test_a_project_the_user_made_is_kept_when_its_book_goes(client, db_session, org_a):
    # Created on /projects/new an hour before its book: not auto-created.
    project = await _project_row(db_session, org_a.org_id, created_at=datetime.now(UTC) - timedelta(hours=1))
    await _book_row(db_session, project, deleted=True)
    await db_session.commit()
    assert str(project.id) in await _listed_ids(client, org_a)


@pytest.mark.asyncio
async def test_a_project_that_never_had_a_book_is_kept(client, db_session, org_a):
    project = await _project_row(db_session, org_a.org_id)
    await db_session.commit()
    assert str(project.id) in await _listed_ids(client, org_a)


@pytest.mark.asyncio
async def test_a_project_with_a_live_book_left_is_kept(client, db_session, org_a):
    project = await _project_row(db_session, org_a.org_id)
    await _book_row(db_session, project, deleted=True)
    await _book_row(db_session, project, title="Survivor")
    await db_session.commit()
    assert str(project.id) in await _listed_ids(client, org_a)


@pytest.mark.asyncio
async def test_the_explicit_marker_wins_over_timing(client, db_session, org_a):
    project = await _project_row(db_session, org_a.org_id, created_at=datetime.now(UTC) - timedelta(days=30))
    book = await _book_row(db_session, project, deleted=True)
    service.mark_auto_created(project, book.id)
    await db_session.commit()
    assert service.is_auto_created(project)
    assert str(project.id) not in await _listed_ids(client, org_a)


@pytest.mark.asyncio
async def test_on_book_deleted_hook(db_session, org_a):
    project = await _project_row(db_session, org_a.org_id)
    keeper = await _project_row(db_session, org_a.org_id, title="Other orphan")
    await _book_row(db_session, project, deleted=True)
    await _book_row(db_session, keeper, deleted=True)
    await db_session.commit()

    with tenant_context(org_a.org_id):
        assert await service.on_book_deleted(db_session, org_a.org_id, project.id) is True
        # Only the named project: the other orphan waits for its own hook / the list.
        await db_session.refresh(keeper)
        assert keeper.deleted_at is None
        assert await service.on_book_deleted(db_session, org_a.org_id, project.id) is False


@pytest.mark.asyncio
async def test_cleanup_never_crosses_orgs(client, db_session, org_a, org_b):
    b_project = await _project_row(db_session, org_b.org_id)
    await _book_row(db_session, b_project, deleted=True)
    await db_session.commit()

    await _listed_ids(client, org_a)  # org A's listing runs org A's cleanup
    with tenant_bypass("test: read org B's row"):
        await db_session.refresh(b_project)
    assert b_project.deleted_at is None

    assert str(b_project.id) not in await _listed_ids(client, org_b)  # org B's own listing does
