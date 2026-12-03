"""The two-org fixtures, and the isolation pattern packages should copy.

This file is both a test of `org_a` / `org_b` and the worked example for every
package in the parallel run. The shape to copy is the last test: create a row
in org A, then assert org B *cannot* reach it.

The negative half is the whole point. "Org A can read its own row" passes
identically against a query with no org filter at all, which is the bug it was
meant to catch — so a test that only asserts the positive case is measuring
nothing. There is precedent in this repo: several suites here asserted a
weaker contract than the code enforced, and satisfying them would have reduced
security rather than improved it.
"""

from __future__ import annotations

import uuid

import pytest

from app.core.security import decode_token


@pytest.mark.asyncio
async def test_the_two_orgs_are_actually_distinct(org_a, org_b):
    """Two orgs, two owners, four distinct ids."""
    assert org_a.org_id != org_b.org_id
    assert org_a.user_id != org_b.user_id
    assert org_a.org.slug != org_b.org.slug


@pytest.mark.asyncio
async def test_each_token_carries_its_own_org(org_a, org_b):
    """The claims the app's dependency reads are the ones we think they are.

    `get_current_user` reads `sub`, `org_id` and `role` off the token. If a
    fixture minted a token missing `org_id`, every request would 401 and every
    isolation test would "pass" for the wrong reason.
    """
    for tenant in (org_a, org_b):
        claims = decode_token(tenant.token)
        assert claims["sub"] == str(tenant.user_id)
        assert claims["org_id"] == str(tenant.org_id)
        assert claims["role"] == "owner"

    assert decode_token(org_a.token)["org_id"] != decode_token(org_b.token)["org_id"]


@pytest.mark.asyncio
async def test_a_project_in_one_org_is_invisible_to_the_other(db_session, client, org_a, org_b):
    """The pattern to copy for every tenant-scoped table a package adds."""
    from app.models.project import Project

    project = Project(
        id=uuid.uuid4(),
        org_id=org_a.org_id,
        title="Only Org A Should See This",
        type="book",
        status="draft",
    )
    db_session.add(project)
    await db_session.commit()

    seen_by_a = await client.get("/api/v1/projects/", headers=org_a.headers)
    assert seen_by_a.status_code == 200
    titles_a = [p["title"] for p in _items(seen_by_a.json())]
    assert "Only Org A Should See This" in titles_a

    # The half that can fail for the right reason.
    seen_by_b = await client.get("/api/v1/projects/", headers=org_b.headers)
    assert seen_by_b.status_code == 200
    titles_b = [p["title"] for p in _items(seen_by_b.json())]
    assert "Only Org A Should See This" not in titles_b
    assert titles_b == []


def _items(payload):
    """Accept either a bare list or a paginated envelope."""
    if isinstance(payload, list):
        return payload
    for key in ("items", "data", "results", "projects"):
        if isinstance(payload.get(key), list):
            return payload[key]
    raise AssertionError(f"unrecognised list payload: {payload!r}")
