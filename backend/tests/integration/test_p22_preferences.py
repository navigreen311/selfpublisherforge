"""P-22 (T-052, T-053): persisted preferences, favorites and onboarding state.

On main every test here fails: ``/api/v1/preferences`` is an empty skeleton
router (every route 404s), the theme lives only in the browser's
localStorage, there is no favorites table, and onboarding progress is never
written anywhere (the wizard keeps its step in React state).
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.core.security import create_access_token, hash_password
from app.models.project import Book, Project
from app.models.user import User, UserSession

BASE = "/api/v1/preferences"


async def _colleague(db, org, role: str = "editor"):
    """A second user in ``org`` with a live session token."""
    user = User(
        id=uuid.uuid4(),
        org_id=org.id,
        email=f"{uuid.uuid4().hex[:8]}@{org.slug}.test",
        password_hash=hash_password("not-a-real-password"),
        name="Colleague",
        role=role,
        is_active=True,
    )
    db.add(user)
    await db.flush()
    login = UserSession(id=uuid.uuid4(), user_id=user.id, expires_at=datetime.now(UTC) + timedelta(days=7))
    db.add(login)
    await db.flush()
    token = create_access_token({"sub": str(user.id), "org_id": str(org.id), "role": role, "sid": str(login.id)})
    await db.commit()
    return user, {"Authorization": f"Bearer {token}"}


async def _project(db, org_id, title="Pinned Project"):
    project = Project(id=uuid.uuid4(), org_id=org_id, title=title, type="book", status="draft")
    db.add(project)
    await db.commit()
    return project


# ---------------------------------------------------------------------------
# Preferences (theme persistence + preferences tab round trip)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_defaults_before_anything_is_saved(client, org_a):
    assert (await client.get(BASE)).status_code in (401, 403)
    resp = await client.get(BASE, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["theme"] == "system"
    assert body["language"] == "en"
    assert body["default_landing_page"] == "/dashboard"
    assert body["date_format"] == "MMM d, yyyy"


@pytest.mark.asyncio
async def test_theme_is_persisted_and_returned(client, org_a):
    resp = await client.patch(BASE, json={"theme": "dark"}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text
    assert resp.json()["theme"] == "dark"

    again = await client.get(BASE, headers=org_a.headers)
    assert again.json()["theme"] == "dark"


@pytest.mark.asyncio
async def test_preferences_tab_round_trip(client, org_a):
    payload = {
        "theme": "light",
        "language": "de",
        "default_landing_page": "/projects",
        "date_format": "yyyy-MM-dd",
    }
    resp = await client.patch(BASE, json=payload, headers=org_a.headers)
    assert resp.status_code == 200, resp.text

    body = (await client.get(BASE, headers=org_a.headers)).json()
    for key, value in payload.items():
        assert body[key] == value

    # A partial update leaves the other fields alone.
    await client.patch(BASE, json={"theme": "dark"}, headers=org_a.headers)
    body = (await client.get(BASE, headers=org_a.headers)).json()
    assert body["theme"] == "dark"
    assert body["language"] == "de"
    assert body["default_landing_page"] == "/projects"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "payload",
    [
        {"theme": "neon"},
        {"language": "fr"},
        {"date_format": "%Y"},
        {"default_landing_page": "https://evil.example"},
        {"default_landing_page": "//evil.example"},
        {"default_landing_page": "dashboard"},
        {"unknown": 1},
    ],
)
async def test_invalid_preferences_are_rejected(client, org_a, payload):
    resp = await client.patch(BASE, json=payload, headers=org_a.headers)
    assert resp.status_code == 422


@pytest.mark.asyncio
async def test_preferences_are_per_user(client, db_session, org_a, org_b):
    await client.patch(BASE, json={"theme": "dark"}, headers=org_a.headers)
    _, colleague_headers = await _colleague(db_session, org_a.org)

    assert (await client.get(BASE, headers=colleague_headers)).json()["theme"] == "system"
    assert (await client.get(BASE, headers=org_b.headers)).json()["theme"] == "system"


@pytest.mark.asyncio
async def test_preferences_refuse_api_keys(client, db_session, org_a):
    from app.modules.users import api_keys

    minted = await api_keys.create_api_key(
        db_session, org_id=org_a.org_id, owner_user_id=org_a.user_id, name="k", scopes=["admin"]
    )
    await db_session.commit()
    resp = await client.get(BASE, headers={"Authorization": f"Bearer {minted['key']}"})
    assert resp.status_code == 403


# ---------------------------------------------------------------------------
# Favorites
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_favorites_crud(client, db_session, org_a):
    project = await _project(db_session, org_a.org_id)

    created = await client.post(
        f"{BASE}/favorites", json={"item_type": "project", "item_id": str(project.id)}, headers=org_a.headers
    )
    assert created.status_code == 201, created.text
    fav = created.json()
    assert fav["label"] == "Pinned Project"
    assert fav["href"] == f"/projects/{project.id}"

    # Idempotent: pinning again returns the same row with 200.
    again = await client.post(
        f"{BASE}/favorites", json={"item_type": "project", "item_id": str(project.id)}, headers=org_a.headers
    )
    assert again.status_code == 200
    assert again.json()["id"] == fav["id"]

    page = await client.post(
        f"{BASE}/favorites",
        json={"item_type": "page", "item_id": "/royalties", "label": "Royalties"},
        headers=org_a.headers,
    )
    assert page.status_code == 201
    assert page.json()["href"] == "/royalties"

    listed = await client.get(f"{BASE}/favorites", headers=org_a.headers)
    assert listed.status_code == 200
    assert {f["item_id"] for f in listed.json()} == {str(project.id), "/royalties"}

    lookup = await client.get(
        f"{BASE}/favorites/lookup", params={"item_type": "project", "item_id": str(project.id)}, headers=org_a.headers
    )
    assert lookup.json()["pinned"] is True
    assert lookup.json()["favorite"]["id"] == fav["id"]

    deleted = await client.delete(f"{BASE}/favorites/{fav['id']}", headers=org_a.headers)
    assert deleted.status_code == 204
    lookup = await client.get(
        f"{BASE}/favorites/lookup", params={"item_type": "project", "item_id": str(project.id)}, headers=org_a.headers
    )
    assert lookup.json() == {"pinned": False, "favorite": None}
    assert (await client.delete(f"{BASE}/favorites/{fav['id']}", headers=org_a.headers)).status_code == 404


@pytest.mark.asyncio
async def test_favorite_book_resolves_through_its_project(client, db_session, org_a, org_b):
    project = await _project(db_session, org_a.org_id)
    book = Book(id=uuid.uuid4(), project_id=project.id, title="Book One")
    db_session.add(book)
    await db_session.commit()

    ok = await client.post(
        f"{BASE}/favorites", json={"item_type": "book", "item_id": str(book.id)}, headers=org_a.headers
    )
    assert ok.status_code == 201
    assert ok.json()["label"] == "Book One"
    assert ok.json()["href"] == f"/writing/{book.id}"

    # Org B cannot pin (and so learn the title of) org A's book.
    leak = await client.post(
        f"{BASE}/favorites", json={"item_type": "book", "item_id": str(book.id)}, headers=org_b.headers
    )
    assert leak.status_code == 404
    assert "Book One" not in leak.text


@pytest.mark.asyncio
async def test_user_b_cannot_see_or_delete_user_as_favorites(client, db_session, org_a):
    project = await _project(db_session, org_a.org_id)
    fav = (
        await client.post(
            f"{BASE}/favorites", json={"item_type": "project", "item_id": str(project.id)}, headers=org_a.headers
        )
    ).json()
    _, colleague = await _colleague(db_session, org_a.org)

    assert (await client.get(f"{BASE}/favorites", headers=colleague)).json() == []
    lookup = await client.get(
        f"{BASE}/favorites/lookup", params={"item_type": "project", "item_id": str(project.id)}, headers=colleague
    )
    assert lookup.json()["pinned"] is False
    assert (await client.delete(f"{BASE}/favorites/{fav['id']}", headers=colleague)).status_code == 404
    # Still there for its owner.
    assert len((await client.get(f"{BASE}/favorites", headers=org_a.headers)).json()) == 1


@pytest.mark.asyncio
async def test_org_b_cannot_reach_org_a_favorites(client, db_session, org_a, org_b):
    project = await _project(db_session, org_a.org_id, title="Secret Project")
    fav = (
        await client.post(
            f"{BASE}/favorites", json={"item_type": "project", "item_id": str(project.id)}, headers=org_a.headers
        )
    ).json()

    assert (await client.get(f"{BASE}/favorites", headers=org_b.headers)).json() == []
    assert (await client.delete(f"{BASE}/favorites/{fav['id']}", headers=org_b.headers)).status_code == 404
    pin = await client.post(
        f"{BASE}/favorites", json={"item_type": "project", "item_id": str(project.id)}, headers=org_b.headers
    )
    assert pin.status_code == 404
    assert "Secret Project" not in pin.text


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("item_type", "item_id", "code"),
    [
        ("page", "https://evil.example", 422),
        ("page", "//evil.example", 422),
        ("project", "not-a-uuid", 404),
        ("project", "00000000-0000-4000-8000-000000000000", 404),
        ("folder", "/x", 422),
    ],
)
async def test_invalid_favorites_are_rejected(client, org_a, item_type, item_id, code):
    # The endpoint exists and accepts a valid pin (so the refusal below is the
    # validator's, not a missing route's)...
    ok = await client.post(f"{BASE}/favorites", json={"item_type": "page", "item_id": "/tax"}, headers=org_a.headers)
    assert ok.status_code == 201
    # ...and refuses this one.
    resp = await client.post(
        f"{BASE}/favorites", json={"item_type": item_type, "item_id": item_id}, headers=org_a.headers
    )
    assert resp.status_code == code


# ---------------------------------------------------------------------------
# Onboarding (User.onboarding_state)
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_onboarding_saved_and_resumed(client, db_session, org_a):
    start = await client.get(f"{BASE}/onboarding", headers=org_a.headers)
    assert start.status_code == 200, start.text
    assert start.json() == {"status": "not_started", "step": None, "project_id": None}

    project = await _project(db_session, org_a.org_id, title="My First Book")
    saved = await client.put(
        f"{BASE}/onboarding",
        json={"status": "in_progress", "step": "kdp", "project_id": str(project.id)},
        headers=org_a.headers,
    )
    assert saved.status_code == 200, saved.text

    # A new "visit" reads the same resume point back.
    resumed = (await client.get(f"{BASE}/onboarding", headers=org_a.headers)).json()
    assert resumed == {"status": "in_progress", "step": "kdp", "project_id": str(project.id)}

    # And it really is on the users row.
    user_id = org_a.user_id
    db_session.expire_all()
    raw = (await db_session.execute(select(User.onboarding_state).where(User.id == user_id))).scalar_one()
    assert raw == "in_progress:kdp"

    done = await client.put(f"{BASE}/onboarding", json={"status": "completed"}, headers=org_a.headers)
    assert done.json()["status"] == "completed"
    assert done.json()["step"] is None


@pytest.mark.asyncio
async def test_onboarding_is_per_user(client, db_session, org_a):
    await client.put(f"{BASE}/onboarding", json={"status": "skipped"}, headers=org_a.headers)
    _, colleague = await _colleague(db_session, org_a.org)
    assert (await client.get(f"{BASE}/onboarding", headers=colleague)).json()["status"] == "not_started"


@pytest.mark.asyncio
async def test_onboarding_rejects_other_orgs_project_and_bad_steps(client, db_session, org_a, org_b):
    project = await _project(db_session, org_a.org_id)
    leak = await client.put(
        f"{BASE}/onboarding",
        json={"status": "in_progress", "step": "ai", "project_id": str(project.id)},
        headers=org_b.headers,
    )
    assert leak.status_code == 404

    no_step = await client.put(f"{BASE}/onboarding", json={"status": "in_progress"}, headers=org_a.headers)
    assert no_step.status_code == 422
    bad_step = await client.put(
        f"{BASE}/onboarding", json={"status": "in_progress", "step": "billing"}, headers=org_a.headers
    )
    assert bad_step.status_code == 422


@pytest.mark.asyncio
async def test_unknown_stored_onboarding_value_reads_as_completed(client, db_session, org_a):
    user = (await db_session.execute(select(User).where(User.id == org_a.user_id))).scalar_one()
    user.onboarding_state = "legacy-value"
    await db_session.commit()
    body = (await client.get(f"{BASE}/onboarding", headers=org_a.headers)).json()
    assert body["status"] == "completed"
