"""P-09 / roadmap P-26: bulk project operations with per-item authorisation.

The test that matters: a batch mixing org A's ids with org B's. Org B's items
must fail one by one with ``not_found`` and stay untouched, while org A's
items succeed in the same request. Fails on main: ``/api/v1/bulk`` has no
routes there, so every call is 404.
"""

from __future__ import annotations

import csv
import io
import json
import uuid

import pytest
from sqlalchemy import select

from app.core.security import create_access_token, hash_password
from app.core.tenant import tenant_bypass, tenant_context
from app.models.platform import PlatformAuditLog, PlatformEvent
from app.models.project import Project
from app.models.user import User, UserSession
from app.modules.bulk_ops import service as bulk_service
from app.modules.bulk_ops.models import ProjectTag

BULK = "/api/v1/bulk/projects"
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


async def _project(client, tenant, title="P", **extra) -> str:
    resp = await client.post(f"{PROJECTS}/", json={"title": title, **extra}, headers=tenant.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()["id"]


async def _row(db_session, project_id: str) -> Project:
    with tenant_bypass("test: read the row"):
        row = (await db_session.execute(select(Project).where(Project.id == uuid.UUID(project_id)))).scalar_one()
        await db_session.refresh(row)
    return row


def _by_id(body) -> dict[str, dict]:
    return {r["project_id"]: r for r in body["results"]}


# ---------------------------------------------------------------------------
# Status
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_status_mixed_orgs_fails_per_item(client, db_session, org_a, org_b):
    a1 = await _project(client, org_a, "A1")
    a2 = await _project(client, org_a, "A2")
    b1 = await _project(client, org_b, "B1")
    missing = str(uuid.uuid4())

    resp = await client.post(
        f"{BULK}/status",
        json={"project_ids": [a1, b1, a2, missing], "status": "archived"},
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert (body["requested"], body["succeeded"], body["failed"]) == (4, 2, 2)
    results = _by_id(body)
    assert results[a1] == {"project_id": a1, "ok": True, "code": "updated", "message": None}
    assert results[a2]["ok"] is True
    # Org B's id and a non-existent id fail identically: no existence oracle.
    assert results[b1]["ok"] is False and results[b1]["code"] == "not_found"
    assert results[missing]["code"] == "not_found"
    assert results[b1]["message"] == results[missing]["message"]

    assert (await _row(db_session, a1)).status.value == "archived"
    assert (await _row(db_session, a2)).status.value == "archived"
    assert (await _row(db_session, b1)).status.value == "draft"  # untouched

    with tenant_bypass("test: read the outbox"):
        events = (
            (await db_session.execute(select(PlatformEvent).where(PlatformEvent.event_type == "project.updated")))
            .scalars()
            .all()
        )
    touched = {e.payload["project_id"] for e in events}
    assert {a1, a2} <= touched
    assert b1 not in touched

    # Same status again: reported unchanged, no new event.
    again = await client.post(f"{BULK}/status", json={"project_ids": [a1], "status": "archived"}, headers=org_a.headers)
    assert again.json()["results"][0]["code"] == "unchanged"


@pytest.mark.asyncio
async def test_duplicates_are_reported_once_and_limits_hold(client, org_a):
    a1 = await _project(client, org_a)
    resp = await client.post(
        f"{BULK}/status", json={"project_ids": [a1, a1, a1], "status": "active"}, headers=org_a.headers
    )
    assert resp.json()["requested"] == 1

    too_many = [str(uuid.uuid4()) for _ in range(201)]
    assert (
        await client.post(f"{BULK}/status", json={"project_ids": too_many, "status": "active"}, headers=org_a.headers)
    ).status_code == 422
    assert (
        await client.post(f"{BULK}/status", json={"project_ids": [], "status": "active"}, headers=org_a.headers)
    ).status_code == 422
    assert (
        await client.post(f"{BULK}/status", json={"project_ids": [a1], "status": "bogus"}, headers=org_a.headers)
    ).status_code == 422


# ---------------------------------------------------------------------------
# Viewer
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_viewer_cannot_bulk_mutate(client, db_session, org_a):
    a1 = await _project(client, org_a)
    viewer = await _viewer_headers(db_session, org_a)
    for path, payload in [
        ("status", {"project_ids": [a1], "status": "archived"}),
        ("tags", {"project_ids": [a1], "add": ["x"]}),
        ("delete", {"project_ids": [a1]}),
    ]:
        resp = await client.post(f"{BULK}/{path}", json=payload, headers=viewer)
        assert resp.status_code == 403, path
    row = await _row(db_session, a1)
    assert row.status.value == "draft" and row.deleted_at is None

    # Export is a read: a viewer may.
    resp = await client.post(f"{BULK}/export", json={"project_ids": [a1]}, headers=viewer)
    assert resp.status_code == 200


@pytest.mark.asyncio
async def test_authorize_item_checks_role_per_item(client, db_session, org_a, org_b):
    """The service decides per item even when called directly (no router guard)."""
    a1 = await _project(client, org_a)
    b1 = await _project(client, org_b)
    viewer = {"org_id": org_a.org_id, "user_id": org_a.user_id, "role": "viewer"}
    with tenant_context(org_a.org_id):
        result = await bulk_service.bulk_set_status(db_session, viewer, [uuid.UUID(a1), uuid.UUID(b1)], "archived")
    codes = {r.project_id: r.code for r in result.results}
    assert codes[uuid.UUID(a1)] == "forbidden"
    assert codes[uuid.UUID(b1)] == "not_found"
    assert result.succeeded == 0
    assert (await _row(db_session, a1)).status.value == "draft"


# ---------------------------------------------------------------------------
# Tags (project_tags)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_tags_add_remove_filter_and_two_orgs(client, db_session, org_a, org_b):
    a1 = await _project(client, org_a, "A1")
    a2 = await _project(client, org_a, "A2")
    b1 = await _project(client, org_b, "B1")

    resp = await client.post(
        f"{BULK}/tags",
        json={"project_ids": [a1, a2, b1], "add": ["  Spring  Launch ", "romance"]},
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    results = _by_id(resp.json())
    assert results[a1]["code"] == "updated" and results[a2]["code"] == "updated"
    assert results[b1]["code"] == "not_found"

    got = (await client.get(f"{PROJECTS}/{a1}", headers=org_a.headers)).json()
    assert got["tags"] == ["romance", "spring launch"]

    resp = await client.post(f"{BULK}/tags", json={"project_ids": [a2], "remove": ["romance"]}, headers=org_a.headers)
    assert resp.json()["results"][0]["code"] == "updated"

    listed = (await client.get(f"{PROJECTS}/?tag=Romance", headers=org_a.headers)).json()
    assert [p["id"] for p in listed["projects"]] == [a1]
    assert {
        p["id"]: p["tags"] for p in (await client.get(f"{PROJECTS}/", headers=org_a.headers)).json()["projects"]
    } == {
        a1: ["romance", "spring launch"],
        a2: ["spring launch"],
    }

    # Org B: its project got no tag, its tag filter finds nothing of org A's,
    # and at the ORM level org A's tag rows do not exist for it.
    assert (await client.get(f"{PROJECTS}/{b1}", headers=org_b.headers)).json()["tags"] == []
    assert (await client.get(f"{PROJECTS}/?tag=romance", headers=org_b.headers)).json()["projects"] == []
    with tenant_context(org_b.org_id):
        assert (await db_session.execute(select(ProjectTag))).scalars().all() == []
    with tenant_context(org_a.org_id):
        assert len((await db_session.execute(select(ProjectTag))).scalars().all()) == 3


@pytest.mark.asyncio
async def test_tag_request_validation(client, org_a):
    a1 = await _project(client, org_a)
    for payload in [
        {"project_ids": [a1]},  # nothing to do
        {"project_ids": [a1], "add": ["   "]},
        {"project_ids": [a1], "add": ["x"], "remove": ["X"]},
        {"project_ids": [a1], "add": [f"t{i}" for i in range(21)]},
    ]:
        assert (await client.post(f"{BULK}/tags", json=payload, headers=org_a.headers)).status_code == 422, payload


# ---------------------------------------------------------------------------
# Delete
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_delete_is_soft_audited_per_item_and_skips_other_org(client, db_session, org_a, org_b):
    a1 = await _project(client, org_a, "A1")
    a2 = await _project(client, org_a, "A2")
    b1 = await _project(client, org_b, "B1")

    resp = await client.post(f"{BULK}/delete", json={"project_ids": [a1, b1, a2]}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    results = _by_id(resp.json())
    assert results[a1]["code"] == "deleted" and results[a2]["code"] == "deleted"
    assert results[b1]["code"] == "not_found"

    assert (await _row(db_session, a1)).deleted_at is not None  # soft: the row is still there
    assert (await _row(db_session, b1)).deleted_at is None
    assert (await client.get(f"{PROJECTS}/{a1}", headers=org_a.headers)).status_code == 404
    assert (await client.get(f"{PROJECTS}/{b1}", headers=org_b.headers)).status_code == 200

    with tenant_bypass("test: read audit and outbox"):
        audits = (
            (await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "project.deleted")))
            .scalars()
            .all()
        )
        events = (
            (await db_session.execute(select(PlatformEvent).where(PlatformEvent.event_type == "project.deleted")))
            .scalars()
            .all()
        )
    assert {a.target_id for a in audits} == {a1, a2}
    assert all(a.metadata_["via"] == "bulk" and a.actor_user_id == org_a.user_id for a in audits)
    assert {e.payload["project_id"] for e in events} == {a1, a2}
    assert all(e.org_id == org_a.org_id for e in events)

    # Deleting again: already deleted -> not_found, no second audit row.
    again = await client.post(f"{BULK}/delete", json={"project_ids": [a1]}, headers=org_a.headers)
    assert again.json()["results"][0]["code"] == "not_found"


@pytest.mark.asyncio
async def test_single_delete_is_audited_too(client, db_session, org_a):
    a1 = await _project(client, org_a)
    assert (await client.delete(f"{PROJECTS}/{a1}", headers=org_a.headers)).status_code == 200
    with tenant_bypass("test: read audit"):
        row = (
            await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "project.deleted"))
        ).scalar_one()
    assert row.target_id == a1
    assert row.metadata_["via"] == "single"


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_export_csv_is_a_real_file_of_the_selected_projects(client, db_session, org_a, org_b):
    pen = (await client.post("/api/v1/pen-names/", json={"name": "Jane Quill"}, headers=org_a.headers)).json()
    a1 = await _project(client, org_a, '=HYPERLINK("http://evil")', genre="mystery", pen_name_id=pen["id"])
    a2 = await _project(client, org_a, "Plain, with comma")
    await _project(client, org_a, "Not selected")
    b1 = await _project(client, org_b, "B secret")
    await client.post(f"{BULK}/tags", json={"project_ids": [a1], "add": ["launch", "q3"]}, headers=org_a.headers)

    resp = await client.post(
        f"{BULK}/export", json={"project_ids": [a1, a2, b1], "format": "csv"}, headers=org_a.headers
    )
    assert resp.status_code == 200, resp.text
    assert resp.headers["content-type"].startswith("text/csv")
    assert resp.headers["content-disposition"].startswith('attachment; filename="projects-')
    assert resp.headers["x-bulk-exported"] == "2"
    assert resp.headers["x-bulk-failed"] == "1"
    assert resp.headers["x-bulk-failed-ids"] == b1

    text = resp.content.decode("utf-8-sig")
    rows = list(csv.DictReader(io.StringIO(text)))
    assert [r["id"] for r in rows] == [a1, a2]
    first = rows[0]
    assert first["title"] == '\'=HYPERLINK("http://evil")'  # formula neutralised
    assert first["genre"] == "mystery"
    assert first["pen_name"] == "Jane Quill"
    assert first["tags"] == "launch; q3"
    assert first["status"] == "draft"
    assert rows[1]["title"] == "Plain, with comma"
    assert "B secret" not in text and "Not selected" not in text

    with tenant_bypass("test: read audit"):
        audit = (
            await db_session.execute(select(PlatformAuditLog).where(PlatformAuditLog.action == "project.exported"))
        ).scalar_one()
    assert audit.metadata_["count"] == 2
    assert set(audit.metadata_["project_ids"]) == {a1, a2}


@pytest.mark.asyncio
async def test_export_json(client, org_a, org_b):
    a1 = await _project(client, org_a, "Json Me")
    b1 = await _project(client, org_b, "B")
    resp = await client.post(f"{BULK}/export", json={"project_ids": [a1, b1], "format": "json"}, headers=org_a.headers)
    assert resp.status_code == 200
    assert resp.headers["content-type"].startswith("application/json")
    data = json.loads(resp.content)
    assert data["count"] == 1
    assert data["projects"][0]["id"] == a1
    assert data["projects"][0]["title"] == "Json Me"
    assert data["projects"][0]["book_count"] == 0
    assert data["failed"] == [{"project_id": b1, "ok": False, "code": "not_found", "message": "Project not found"}]
