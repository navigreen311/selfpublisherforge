"""Tenant guard (P-00, decision D-6): app/core/tenant.py + the Session hook.

Every test here fails on main, where app.core.tenant does not exist (the
module import fails) and nothing filters a query by org automatically.
"""

from __future__ import annotations

import logging
import uuid

import pytest
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.orm import aliased, selectinload

from app.core.tenant import (
    TenantContextMissingError,
    UnscopedTenantWriteError,
    get_bypass_reason,
    get_current_org,
    tenant_bypass,
    tenant_context,
    tenant_tables,
)
from app.models.organization import Organization
from app.models.project import PenName, Project

ORG_A = uuid.uuid4()
ORG_B = uuid.uuid4()


async def _seed(db) -> dict[str, uuid.UUID]:
    """Two orgs, each with a pen name and a project; plus one cross-org row."""
    ids: dict[str, uuid.UUID] = {}
    for label, org in (("a", ORG_A), ("b", ORG_B)):
        db.add(Organization(id=org, name=f"Org {label}", slug=f"org-{label}-{org.hex[:6]}"))
    await db.flush()
    for label, org in (("a", ORG_A), ("b", ORG_B)):
        pen = PenName(id=uuid.uuid4(), org_id=org, name=f"pen-{label}")
        db.add(pen)
        await db.flush()
        proj = Project(id=uuid.uuid4(), org_id=org, title=f"project-{label}", type="book", pen_name_id=pen.id)
        db.add(proj)
        ids[f"pen_{label}"] = pen.id
        ids[f"project_{label}"] = proj.id
    # A corrupt row: org A's project pointing at org B's pen name.
    cross = Project(id=uuid.uuid4(), org_id=ORG_A, title="cross", type="book", pen_name_id=ids["pen_b"])
    db.add(cross)
    ids["project_cross"] = cross.id
    await db.flush()
    db.expunge_all()  # later loads must go through SQL, not the identity map
    return ids


@pytest.fixture
async def seeded(db_session):
    with tenant_bypass("test seed"):
        ids = await _seed(db_session)
    return db_session, ids


# ---------------------------------------------------------------------------
# What counts as a tenant table
# ---------------------------------------------------------------------------


def test_tenant_tables_are_exactly_the_tenantmodel_subclasses():
    names = {t.name for t in tenant_tables()}
    assert {"projects", "pen_names", "series"} <= names
    # BaseModel tables with an org_id are deliberately NOT guarded.
    assert "users" not in names
    assert "organizations" not in names
    assert "platform_audit_log" not in names


# ---------------------------------------------------------------------------
# SELECT scoping
# ---------------------------------------------------------------------------


async def test_select_is_filtered_to_the_context_org(seeded):
    db, ids = seeded
    with tenant_context(ORG_B):
        rows = (await db.execute(select(Project))).scalars().all()
    assert {r.id for r in rows} == {ids["project_b"]}


async def test_column_and_count_selects_are_filtered(seeded):
    db, ids = seeded
    with tenant_context(ORG_A):
        titles = set((await db.execute(select(Project.title))).scalars().all())
        count = (await db.execute(select(func.count()).select_from(Project))).scalar()
    assert titles == {"project-a", "cross"}
    assert count == 2


async def test_get_by_primary_key_of_another_org_returns_none(seeded):
    db, ids = seeded
    with tenant_context(ORG_A):
        assert await db.get(Project, ids["project_b"]) is None
        assert (await db.get(Project, ids["project_a"])) is not None


async def test_explicit_filter_for_another_org_still_returns_nothing(seeded):
    """The guard ANDs with the explicit filter; it never widens a query."""
    db, ids = seeded
    with tenant_context(ORG_A):
        rows = (await db.execute(select(Project).where(Project.org_id == ORG_B))).scalars().all()
    assert rows == []


async def test_joined_tenant_entity_is_filtered(seeded):
    db, ids = seeded
    with tenant_context(ORG_A):
        rows = (
            await db.execute(select(Project.title, PenName.name).join(PenName, Project.pen_name_id == PenName.id))
        ).all()
    # The cross-org project's pen name belongs to org B, so the join drops it.
    assert rows == [("project-a", "pen-a")]


async def test_aliased_entity_is_filtered(seeded):
    db, ids = seeded
    other = aliased(Project)
    with tenant_context(ORG_B):
        rows = (await db.execute(select(other.id))).scalars().all()
    assert rows == [ids["project_b"]]


async def test_subquery_is_filtered(seeded):
    db, ids = seeded
    with tenant_context(ORG_B):
        inner = select(Project.id).where(Project.title.like("project-%")).scalar_subquery()
        rows = (
            (
                await db.execute(
                    select(PenName.name).where(PenName.id.in_(select(Project.pen_name_id).where(Project.id.in_(inner))))
                )
            )
            .scalars()
            .all()
        )
    assert rows == ["pen-b"]


async def test_relationship_loads_inherit_the_criteria(seeded):
    db, ids = seeded
    with tenant_context(ORG_B):
        pens = (await db.execute(select(PenName).options(selectinload(PenName.projects)))).scalars().all()
    assert len(pens) == 1
    # Org A's "cross" project points at org B's pen name; it must not be
    # loaded into org B's relationship collection.
    assert {p.title for p in pens[0].projects} == {"project-b"}


async def test_raw_sql_and_non_tenant_tables_are_not_touched(seeded):
    db, _ = seeded
    # No context at all: Organization is not a TenantModel, text() has no ORM entity.
    orgs = (await db.execute(select(Organization))).scalars().all()
    assert len(orgs) == 2
    assert (await db.execute(text("SELECT count(*) FROM projects"))).scalar() == 3


# ---------------------------------------------------------------------------
# No context: fail closed
# ---------------------------------------------------------------------------


async def test_tenant_query_without_context_raises(seeded):
    db, _ = seeded
    assert get_current_org() is None
    with pytest.raises(TenantContextMissingError, match="projects"):
        await db.execute(select(Project))


async def test_tenant_join_without_context_raises(seeded):
    db, _ = seeded
    with pytest.raises(TenantContextMissingError):
        await db.execute(select(Organization).join(Project, Project.org_id == Organization.id))


# ---------------------------------------------------------------------------
# UPDATE / DELETE statements
# ---------------------------------------------------------------------------


async def test_unscoped_update_is_refused(seeded):
    db, ids = seeded
    with tenant_context(ORG_A), pytest.raises(UnscopedTenantWriteError, match="projects"):
        await db.execute(update(Project).where(Project.id == ids["project_b"]).values(title="pwned"))


async def test_unscoped_delete_is_refused(seeded):
    db, ids = seeded
    with tenant_context(ORG_A), pytest.raises(UnscopedTenantWriteError):
        await db.execute(delete(Project).where(Project.id == ids["project_b"]))


async def test_unscoped_write_is_refused_even_without_context(seeded):
    db, ids = seeded
    with pytest.raises(UnscopedTenantWriteError):
        await db.execute(update(Project).values(title="everything"))


async def test_scoped_update_is_allowed(seeded):
    db, ids = seeded
    with tenant_context(ORG_A):
        await db.execute(
            update(Project).where(Project.id == ids["project_a"], Project.org_id == ORG_A).values(title="renamed")
        )
        title = (await db.execute(select(Project.title).where(Project.id == ids["project_a"]))).scalar_one()
    assert title == "renamed"


async def test_non_tenant_update_is_not_affected(seeded):
    db, _ = seeded
    await db.execute(update(Organization).where(Organization.id == ORG_A).values(name="renamed org"))


# ---------------------------------------------------------------------------
# Bypass
# ---------------------------------------------------------------------------


async def test_bypass_crosses_orgs_and_is_logged(seeded, caplog):
    db, _ = seeded
    caplog.set_level(logging.INFO, logger="app.core.tenant")
    with tenant_bypass("platform admin: list every project"):
        assert get_bypass_reason() == "platform admin: list every project"
        rows = (await db.execute(select(Project))).scalars().all()
        await db.execute(update(Project).values(title="bulk"))
    assert len(rows) == 3
    assert get_bypass_reason() is None
    messages = [r.getMessage() for r in caplog.records if r.name == "app.core.tenant"]
    assert any("platform admin: list every project" in m for m in messages)


def test_bypass_requires_a_reason():
    with pytest.raises(ValueError), tenant_bypass("  "):
        pass


async def test_innermost_context_wins(seeded):
    db, ids = seeded
    with tenant_context(ORG_A):
        with tenant_bypass("nested bypass"):
            assert len((await db.execute(select(Project))).scalars().all()) == 3
            with tenant_context(ORG_B):
                rows = (await db.execute(select(Project.id))).scalars().all()
                assert rows == [ids["project_b"]]
        assert get_current_org() == ORG_A
    assert get_current_org() is None


# ---------------------------------------------------------------------------
# The request path: get_current_user sets the context, each request is clean
# ---------------------------------------------------------------------------


async def test_get_current_user_sets_the_org_context(db_session, org_a):
    from fastapi.security import HTTPAuthorizationCredentials

    from app.core.dependencies import get_current_user

    assert get_current_org() is None
    user = await get_current_user(
        HTTPAuthorizationCredentials(scheme="Bearer", credentials=org_a.token),
        db_session,
    )
    assert user["org_id"] == org_a.org_id
    assert get_current_org() == org_a.org_id


async def test_each_request_starts_without_context_or_bypass():
    """A bypass in the caller's context must not leak into a request."""
    from fastapi import FastAPI
    from httpx import ASGITransport, AsyncClient

    from app.core.tenant import TenantContextMiddleware

    seen: dict[str, object] = {}
    inner = FastAPI()

    @inner.get("/probe")
    async def probe():
        seen["org"] = get_current_org()
        seen["bypass"] = get_bypass_reason()
        return {}

    app = TenantContextMiddleware(inner)
    with tenant_bypass("caller bypass"):
        async with AsyncClient(transport=ASGITransport(app=app), base_url="http://t") as c:
            await c.get("/probe")
        assert get_bypass_reason() == "caller bypass"
    assert seen == {"org": None, "bypass": None}


async def test_authenticated_request_only_sees_its_own_org(client, db_session, org_a, org_b):
    """End to end through a real route: org B cannot fetch org A's project."""
    with tenant_bypass("seed"):
        proj = Project(id=uuid.uuid4(), org_id=org_a.org_id, title="A's book", type="book")
        db_session.add(proj)
        await db_session.commit()

    own = await client.get(f"/api/v1/projects/{proj.id}", headers=org_a.headers)
    other = await client.get(f"/api/v1/projects/{proj.id}", headers=org_b.headers)
    assert own.status_code == 200
    assert other.status_code == 404
