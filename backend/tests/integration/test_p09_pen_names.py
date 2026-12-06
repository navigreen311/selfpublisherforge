"""P-09 / roadmap P-20: pen names -- CRUD, default, assignment, delete rule, analytics.

Through the HTTP API on the test database, with two real orgs. Fails on main:
``/api/v1/pen-names`` has no routes there (every call is 404/405) and
``PUT /projects/{id}/pen-name`` does not exist.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime
from decimal import Decimal

import pytest
from sqlalchemy import select

from app.core.security import create_access_token, hash_password
from app.core.tenant import tenant_bypass, tenant_context
from app.models.platform import PlatformAuditLog, PlatformEvent
from app.models.project import Book, BookFormat, BookStatus, PenName, Project
from app.models.user import User, UserSession
from app.modules.pen_names.models import PenNameProfile

PEN = "/api/v1/pen-names"
PROJECTS = "/api/v1/projects"


async def _viewer_headers(db_session, tenant) -> dict[str, str]:
    user = User(
        id=uuid.uuid4(),
        org_id=tenant.org_id,
        email=f"viewer-{uuid.uuid4().hex[:6]}@{tenant.org.slug}.test",
        password_hash=hash_password("not-a-real-password"),
        name="Viewer",
        role="viewer",
        is_active=True,
    )
    db_session.add(user)
    await db_session.flush()
    login = UserSession(id=uuid.uuid4(), user_id=user.id)
    db_session.add(login)
    await db_session.flush()
    token = create_access_token(
        {"sub": str(user.id), "org_id": str(tenant.org_id), "role": "viewer", "sid": str(login.id)}
    )
    return {"Authorization": f"Bearer {token}"}


async def _pen(client, tenant, name="Jane Quill", **extra) -> dict:
    resp = await client.post(f"{PEN}/", json={"name": name, **extra}, headers=tenant.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _project(client, tenant, title="A Project", **extra) -> dict:
    resp = await client.post(f"{PROJECTS}/", json={"title": title, **extra}, headers=tenant.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


# ---------------------------------------------------------------------------
# CRUD
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_create_list_get_update(client, org_a):
    created = await _pen(
        client,
        org_a,
        name="  Jane Quill ",
        bio="Writes cosy mysteries.",
        photo_url="https://cdn.example.com/jane.jpg",
        website="https://janequill.example.com",
    )
    assert created["name"] == "Jane Quill"
    assert created["photo_url"] == "https://cdn.example.com/jane.jpg"
    assert created["website"] == "https://janequill.example.com"
    assert created["is_default"] is False
    assert created["project_count"] == 0

    listed = (await client.get(f"{PEN}/", headers=org_a.headers)).json()
    assert listed["total"] == 1
    assert listed["pen_names"][0]["id"] == created["id"]

    got = await client.get(f"{PEN}/{created['id']}", headers=org_a.headers)
    assert got.status_code == 200
    assert got.json()["bio"] == "Writes cosy mysteries."

    patched = await client.patch(
        f"{PEN}/{created['id']}",
        json={"name": "J. Quill", "photo_url": "", "website": "http://jq.example.org"},
        headers=org_a.headers,
    )
    assert patched.status_code == 200, patched.text
    body = patched.json()
    assert body["name"] == "J. Quill"
    assert body["photo_url"] is None  # "" clears
    assert body["website"] == "http://jq.example.org"
    assert body["bio"] == "Writes cosy mysteries."  # untouched


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "field,value",
    [
        ("photo_url", "javascript:alert(1)"),
        ("website", "data:text/html,<script>alert(1)</script>"),
        ("website", "ftp://example.com"),
        ("website", "not a url"),
    ],
)
async def test_urls_must_be_http(client, org_a, field, value):
    resp = await client.post(f"{PEN}/", json={"name": "X", field: value}, headers=org_a.headers)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_viewer_reads_but_cannot_write(client, db_session, org_a):
    pen = await _pen(client, org_a)
    viewer = await _viewer_headers(db_session, org_a)
    assert (await client.get(f"{PEN}/", headers=viewer)).status_code == 200
    assert (await client.post(f"{PEN}/", json={"name": "V"}, headers=viewer)).status_code == 403
    assert (await client.patch(f"{PEN}/{pen['id']}", json={"name": "V"}, headers=viewer)).status_code == 403
    assert (await client.delete(f"{PEN}/{pen['id']}", headers=viewer)).status_code == 403
    assert (await client.put(f"{PEN}/default", json={"pen_name_id": pen["id"]}, headers=viewer)).status_code == 403


# ---------------------------------------------------------------------------
# Default pen name
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_default_is_unique_and_applies_to_new_projects(client, org_a):
    first = await _pen(client, org_a, name="First", is_default=True)
    second = await _pen(client, org_a, name="Second")

    assert (await client.get(f"{PEN}/default", headers=org_a.headers)).json()["default_pen_name_id"] == first["id"]
    project = await _project(client, org_a, title="Gets the default")
    assert project["pen_name_id"] == first["id"]

    # Making another the default clears the first.
    resp = await client.put(f"{PEN}/default", json={"pen_name_id": second["id"]}, headers=org_a.headers)
    assert resp.status_code == 200
    listed = (await client.get(f"{PEN}/", headers=org_a.headers)).json()
    defaults = [p["id"] for p in listed["pen_names"] if p["is_default"]]
    assert defaults == [second["id"]]
    assert listed["default_pen_name_id"] == second["id"]

    # PATCH is_default=true does the same.
    await client.patch(f"{PEN}/{first['id']}", json={"is_default": True}, headers=org_a.headers)
    listed = (await client.get(f"{PEN}/", headers=org_a.headers)).json()
    assert [p["id"] for p in listed["pen_names"] if p["is_default"]] == [first["id"]]

    # An explicit pen name wins over the default.
    explicit = await _project(client, org_a, title="Explicit", pen_name_id=second["id"])
    assert explicit["pen_name_id"] == second["id"]

    # Clearing the default: new projects get none.
    await client.put(f"{PEN}/default", json={"pen_name_id": None}, headers=org_a.headers)
    assert (await client.get(f"{PEN}/default", headers=org_a.headers)).json()["default_pen_name_id"] is None
    assert (await _project(client, org_a, title="No default"))["pen_name_id"] is None


@pytest.mark.asyncio
async def test_default_cannot_point_at_another_org(client, org_a, org_b):
    b_pen = await _pen(client, org_b, name="B's")
    resp = await client.put(f"{PEN}/default", json={"pen_name_id": b_pen["id"]}, headers=org_a.headers)
    assert resp.status_code == 404


# ---------------------------------------------------------------------------
# Assignment
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_assign_and_unassign_pen_name(client, db_session, org_a):
    pen = await _pen(client, org_a)
    project = await _project(client, org_a)

    resp = await client.put(
        f"{PROJECTS}/{project['id']}/pen-name", json={"pen_name_id": pen["id"]}, headers=org_a.headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.json()["pen_name_id"] == pen["id"]
    assert (await client.get(f"{PEN}/{pen['id']}", headers=org_a.headers)).json()["project_count"] == 1

    # The projects list can filter by pen name.
    listed = (await client.get(f"{PROJECTS}/?pen_name_id={pen['id']}", headers=org_a.headers)).json()
    assert [p["id"] for p in listed["projects"]] == [project["id"]]

    with tenant_bypass("test: read the outbox"):
        events = (
            (await db_session.execute(select(PlatformEvent).where(PlatformEvent.event_type == "project.updated")))
            .scalars()
            .all()
        )
    assert any(e.payload.get("project_id") == project["id"] and "pen_name_id" in e.payload["changes"] for e in events)

    resp = await client.put(f"{PROJECTS}/{project['id']}/pen-name", json={"pen_name_id": None}, headers=org_a.headers)
    assert resp.json()["pen_name_id"] is None


@pytest.mark.asyncio
async def test_assignment_across_orgs_is_404(client, org_a, org_b):
    a_pen = await _pen(client, org_a)
    a_project = await _project(client, org_a)
    b_pen = await _pen(client, org_b)
    b_project = await _project(client, org_b)

    # Org A's project, org B's pen name.
    resp = await client.put(
        f"{PROJECTS}/{a_project['id']}/pen-name", json={"pen_name_id": b_pen["id"]}, headers=org_a.headers
    )
    assert resp.status_code == 404
    # Org B acting on org A's project.
    resp = await client.put(
        f"{PROJECTS}/{a_project['id']}/pen-name", json={"pen_name_id": b_pen["id"]}, headers=org_b.headers
    )
    assert resp.status_code == 404
    # Creating a project with another org's pen name.
    resp = await client.post(f"{PROJECTS}/", json={"title": "x", "pen_name_id": a_pen["id"]}, headers=org_b.headers)
    assert resp.status_code == 404
    assert b_project["pen_name_id"] is None


# ---------------------------------------------------------------------------
# Delete: explicit decision when projects use the pen name
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_in_use_is_409_listing_projects(client, db_session, org_a):
    pen = await _pen(client, org_a)
    p1 = await _project(client, org_a, title="Alpha", pen_name_id=pen["id"])
    p2 = await _project(client, org_a, title="Beta", pen_name_id=pen["id"])

    resp = await client.delete(f"{PEN}/{pen['id']}", headers=org_a.headers)
    assert resp.status_code == 409, resp.text
    err = resp.json()["error"]
    assert err["code"] == "PEN_NAME_IN_USE"
    assert {d["project_id"] for d in err["details"]} == {p1["id"], p2["id"]}
    assert {d["title"] for d in err["details"]} == {"Alpha", "Beta"}

    # Nothing changed.
    assert (await client.get(f"{PEN}/{pen['id']}", headers=org_a.headers)).status_code == 200
    assert (await client.get(f"{PROJECTS}/{p1['id']}", headers=org_a.headers)).json()["pen_name_id"] == pen["id"]


@pytest.mark.asyncio
async def test_delete_with_reassign_moves_projects(client, db_session, org_a):
    old = await _pen(client, org_a, name="Old", is_default=True)
    new = await _pen(client, org_a, name="New")
    p1 = await _project(client, org_a, title="Alpha", pen_name_id=old["id"])

    resp = await client.delete(f"{PEN}/{old['id']}?reassign_to={new['id']}", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["reassigned_to"] == new["id"]
    assert body["reassigned_project_ids"] == [p1["id"]]

    assert (await client.get(f"{PROJECTS}/{p1['id']}", headers=org_a.headers)).json()["pen_name_id"] == new["id"]
    assert (await client.get(f"{PEN}/{old['id']}", headers=org_a.headers)).status_code == 404
    listed = (await client.get(f"{PEN}/", headers=org_a.headers)).json()
    assert [p["id"] for p in listed["pen_names"]] == [new["id"]]
    assert listed["default_pen_name_id"] is None  # the deleted default is not the default any more

    with tenant_bypass("test: read audit"):
        row = (
            await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "pen_name.deleted"))
        ).scalar_one()
        soft = (await db_session.execute(select(PenName).where(PenName.id == uuid.UUID(old["id"])))).scalar_one()
    assert row.target_id == old["id"]
    assert row.metadata_["reassigned_to"] == new["id"]
    assert row.actor_user_id == org_a.user_id
    assert soft.deleted_at is not None  # soft delete


@pytest.mark.asyncio
async def test_delete_with_unassign_clears_projects(client, org_a):
    pen = await _pen(client, org_a)
    p1 = await _project(client, org_a, pen_name_id=pen["id"])
    resp = await client.delete(f"{PEN}/{pen['id']}?unassign=true", headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["unassigned_project_ids"] == [p1["id"]]
    assert (await client.get(f"{PROJECTS}/{p1['id']}", headers=org_a.headers)).json()["pen_name_id"] is None


@pytest.mark.asyncio
async def test_delete_unused_needs_no_decision(client, org_a):
    pen = await _pen(client, org_a)
    resp = await client.delete(f"{PEN}/{pen['id']}", headers=org_a.headers)
    assert resp.status_code == 200
    assert (await client.get(f"{PEN}/{pen['id']}", headers=org_a.headers)).status_code == 404


@pytest.mark.asyncio
async def test_delete_bad_reassign_targets(client, org_a, org_b):
    pen = await _pen(client, org_a)
    other = await _pen(client, org_a, name="Other")
    await _project(client, org_a, pen_name_id=pen["id"])
    b_pen = await _pen(client, org_b)

    assert (
        await client.delete(f"{PEN}/{pen['id']}?reassign_to={b_pen['id']}", headers=org_a.headers)
    ).status_code == 404
    assert (await client.delete(f"{PEN}/{pen['id']}?reassign_to={pen['id']}", headers=org_a.headers)).status_code == 422
    both = await client.delete(f"{PEN}/{pen['id']}?reassign_to={other['id']}&unassign=true", headers=org_a.headers)
    assert both.status_code == 422
    # Still there after all three refusals.
    assert (await client.get(f"{PEN}/{pen['id']}", headers=org_a.headers)).status_code == 200


# ---------------------------------------------------------------------------
# Two-org negatives for pen_names and pen_name_profiles
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_other_org_cannot_see_or_touch_pen_names(client, db_session, org_a, org_b):
    pen = await _pen(client, org_a, photo_url="https://cdn.example.com/a.jpg", is_default=True)

    assert (await client.get(f"{PEN}/", headers=org_b.headers)).json() == {
        "pen_names": [],
        "total": 0,
        "default_pen_name_id": None,
    }
    assert (await client.get(f"{PEN}/default", headers=org_b.headers)).json()["default_pen_name_id"] is None
    for method, path in [
        ("GET", f"{PEN}/{pen['id']}"),
        ("GET", f"{PEN}/{pen['id']}/analytics"),
        ("PATCH", f"{PEN}/{pen['id']}"),
        ("DELETE", f"{PEN}/{pen['id']}"),
    ]:
        resp = await client.request(
            method, path, json={"name": "hijack"} if method == "PATCH" else None, headers=org_b.headers
        )
        assert resp.status_code == 404, (method, path, resp.status_code)
    assert (await client.get(f"{PEN}/analytics", headers=org_b.headers)).json()["items"] == []

    # The profile row is invisible from org B at the ORM level too.
    with tenant_context(org_b.org_id):
        assert (await db_session.execute(select(PenNameProfile))).scalars().all() == []
    with tenant_context(org_a.org_id):
        rows = (await db_session.execute(select(PenNameProfile))).scalars().all()
    assert [str(r.pen_name_id) for r in rows] == [pen["id"]]
    assert (await client.get(f"{PEN}/{pen['id']}", headers=org_a.headers)).json()["name"] == "Jane Quill"


# ---------------------------------------------------------------------------
# Analytics
# ---------------------------------------------------------------------------


async def _book(db_session, project_id, title="Book", deleted=False) -> Book:
    book = Book(
        id=uuid.uuid4(),
        project_id=uuid.UUID(project_id),
        title=title,
        format=BookFormat.EBOOK,
        status=BookStatus.DRAFT,
        deleted_at=datetime.now(UTC) if deleted else None,
    )
    db_session.add(book)
    await db_session.flush()
    return book


async def _royalty(db_session, org_id, book_id, amount, currency="USD"):
    from app.modules.analytics.models import RoyaltyRecord

    now = datetime.now(UTC)
    db_session.add(
        RoyaltyRecord(
            org_id=org_id,
            book_id=book_id,
            platform="kdp",
            title="t",
            net_revenue=Decimal(amount),
            gross_revenue=Decimal(amount),
            currency=currency,
            period_start=now,
            period_end=now,
        )
    )
    await db_session.flush()


@pytest.mark.asyncio
async def test_analytics_counts_and_attributable_revenue(client, db_session, org_a, org_b):
    pen = await _pen(client, org_a, name="Counted")
    idle = await _pen(client, org_a, name="Idle")
    p1 = await _project(client, org_a, title="P1", pen_name_id=pen["id"])
    p2 = await _project(client, org_a, title="P2", pen_name_id=pen["id"])
    b1 = await _book(db_session, p1["id"])
    b2 = await _book(db_session, p2["id"])
    gone = await _book(db_session, p2["id"], deleted=True)
    await _royalty(db_session, org_a.org_id, b1.id, "10.50")
    await _royalty(db_session, org_a.org_id, b2.id, "4.25")
    await _royalty(db_session, org_a.org_id, b2.id, "3.00", currency="GBP")
    await _royalty(db_session, org_a.org_id, gone.id, "99.00")  # deleted book: not counted
    await _royalty(db_session, org_a.org_id, None, "50.00")  # unattributable: not counted
    # Org B's record on org A's book id must not be summed into org A.
    await _royalty(db_session, org_b.org_id, b1.id, "1000.00")
    await db_session.commit()

    one = await client.get(f"{PEN}/{pen['id']}/analytics", headers=org_a.headers)
    assert one.status_code == 200, one.text
    body = one.json()
    assert body["project_count"] == 2
    assert body["book_count"] == 2
    assert {(r["currency"], r["net_revenue"], r["record_count"]) for r in body["revenue"]} == {
        ("GBP", "3.00", 1),
        ("USD", "14.75", 2),
    }
    assert "royalty_records.net_revenue" in body["revenue_basis"]

    every = (await client.get(f"{PEN}/analytics", headers=org_a.headers)).json()
    by_name = {i["name"]: i for i in every["items"]}
    assert by_name["Idle"]["project_count"] == 0
    assert by_name["Idle"]["revenue"] == []
    assert by_name["Counted"]["book_count"] == 2
    assert idle["id"] in {i["pen_name_id"] for i in every["items"]}


@pytest.mark.asyncio
async def test_deleted_project_leaves_counts(client, org_a):
    pen = await _pen(client, org_a)
    p1 = await _project(client, org_a, pen_name_id=pen["id"])
    await client.delete(f"{PROJECTS}/{p1['id']}", headers=org_a.headers)
    assert (await client.get(f"{PEN}/{pen['id']}", headers=org_a.headers)).json()["project_count"] == 0
    # ... and a deleted project does not block deleting the pen name.
    assert (await client.delete(f"{PEN}/{pen['id']}", headers=org_a.headers)).status_code == 200


@pytest.mark.asyncio
async def test_project_row_is_really_assigned(client, db_session, org_a):
    pen = await _pen(client, org_a)
    project = await _project(client, org_a)
    await client.put(f"{PROJECTS}/{project['id']}/pen-name", json={"pen_name_id": pen["id"]}, headers=org_a.headers)
    with tenant_bypass("test: read the row"):
        row = (await db_session.execute(select(Project).where(Project.id == uuid.UUID(project["id"])))).scalar_one()
    assert str(row.pen_name_id) == pen["id"]
