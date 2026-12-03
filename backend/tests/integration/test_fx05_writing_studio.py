"""FX-05: the Writing Studio reads and writes the database, scoped by org.

Every route in ai_writing/router.py used to be checked only for a bearer token,
and 18 of them returned fixtures: GET /books listed the same three invented
books for everyone, POST /manuscripts returned a placeholder that was never
saved, DELETE on a chapter said "deleted" and deleted nothing. These tests go
through the HTTP API against the test database, so a route that answers
without persisting -- or that answers another org -- fails here.
"""

from __future__ import annotations

import base64
import uuid
from pathlib import Path

import pytest
from sqlalchemy import select

from app.core.security import create_access_token, hash_password
from app.models.content import Chapter, ChapterVersion, Manuscript
from app.models.project import Book, Project
from app.models.user import User, UserSession

# Tenant guard (D-6): these tests call services and query the DB directly, with
# no request to set an org context; they pass explicit org ids and test the
# services' own filters, so the test body runs inside an explicit bypass.
pytestmark = pytest.mark.usefixtures("tenant_bypass")

ROUTER = Path(__file__).resolve().parents[2] / "app" / "modules" / "ai_writing" / "router.py"


async def _create_book(client, tenant, title="My Real Book", **extra):
    resp = await client.post("/api/v1/books", json={"title": title, **extra}, headers=tenant.headers)
    assert resp.status_code == 201, resp.text
    return resp.json()


async def _create_chapter(client, tenant, book_id, title="Chapter 1", content="", order=1):
    resp = await client.post(
        f"/api/v1/books/{book_id}/manuscript/chapters",
        json={"title": title, "content": content, "order": order},
        headers=tenant.headers,
    )
    assert resp.status_code == 201, resp.text
    return resp.json()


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
    # get_current_user (FX-01) only accepts tokens bound to a live session (`sid`).
    login = UserSession(id=uuid.uuid4(), user_id=user.id)
    db_session.add(login)
    await db_session.flush()
    token = create_access_token(
        {"sub": str(user.id), "org_id": str(tenant.org_id), "role": "viewer", "sid": str(login.id)}
    )
    return {"Authorization": f"Bearer {token}"}


# ---------------------------------------------------------------------------
# Books
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_new_book_is_a_real_row_and_appears_in_the_list(client, db_session, org_a):
    # An org with no books lists none -- not the three sample books.
    empty = await client.get("/api/v1/books", headers=org_a.headers)
    assert empty.status_code == 200
    assert empty.json() == []

    created = await _create_book(client, org_a, title="The Lighthouse Keeper", genre="Fiction", description="Sea.")
    assert created["title"] == "The Lighthouse Keeper"
    assert created["status"] == "draft"
    assert created["genre"] == "Fiction"
    assert created["chapter_count"] == 0

    book = (await db_session.execute(select(Book).where(Book.id == uuid.UUID(created["id"])))).scalar_one()
    project = (await db_session.execute(select(Project).where(Project.id == book.project_id))).scalar_one()
    assert project.org_id == org_a.org_id
    assert (
        await db_session.execute(select(Manuscript).where(Manuscript.book_id == book.id))
    ).scalar_one_or_none() is not None

    # "After reload": a fresh request lists it.
    listed = (await client.get("/api/v1/books", headers=org_a.headers)).json()
    assert [b["id"] for b in listed] == [created["id"]]

    detail = await client.get(f"/api/v1/books/{created['id']}", headers=org_a.headers)
    assert detail.status_code == 200
    assert detail.json()["title"] == "The Lighthouse Keeper"


@pytest.mark.asyncio
async def test_new_manuscript_modal_route_creates_a_book(client, org_a):
    resp = await client.post(
        "/api/v1/manuscripts", json={"title": "From The Modal", "type": "series"}, headers=org_a.headers
    )
    assert resp.status_code == 201, resp.text
    body = resp.json()
    assert body["metadata"]["type"] == "series"

    listed = (await client.get("/api/v1/manuscripts", headers=org_a.headers)).json()
    assert body["id"] in [b["id"] for b in listed]
    # The id is the book id the editor route uses.
    manuscript = await client.get(f"/api/v1/books/{body['id']}/manuscript", headers=org_a.headers)
    assert manuscript.status_code == 200
    assert manuscript.json()["title"] == "From The Modal"


@pytest.mark.asyncio
async def test_book_update_and_delete_persist(client, db_session, org_a):
    book = await _create_book(client, org_a)

    patched = await client.patch(
        f"/api/v1/manuscripts/{book['id']}",
        json={"title": "Renamed", "status": "archived", "target_word_count": 80000},
        headers=org_a.headers,
    )
    assert patched.status_code == 200, patched.text
    assert patched.json()["title"] == "Renamed"
    assert patched.json()["status"] == "archived"
    assert patched.json()["target_word_count"] == 80000

    deleted = await client.delete(f"/api/v1/books/{book['id']}", headers=org_a.headers)
    assert deleted.status_code == 200
    assert (await client.get("/api/v1/books", headers=org_a.headers)).json() == []
    assert (await client.get(f"/api/v1/books/{book['id']}", headers=org_a.headers)).status_code == 404

    row = (await db_session.execute(select(Book).where(Book.id == uuid.UUID(book["id"])))).scalar_one()
    assert row.deleted_at is not None


@pytest.mark.asyncio
async def test_book_can_be_moved_into_an_existing_project_of_the_same_org_only(client, db_session, org_a, org_b):
    book = await _create_book(client, org_a)
    other = Project(org_id=org_b.org_id, title="B's project", type="book")
    mine = Project(org_id=org_a.org_id, title="A's project", type="book")
    db_session.add_all([other, mine])
    await db_session.flush()

    refused = await client.patch(
        f"/api/v1/books/{book['id']}", json={"project_id": str(other.id)}, headers=org_a.headers
    )
    assert refused.status_code == 404

    moved = await client.patch(f"/api/v1/books/{book['id']}", json={"project_id": str(mine.id)}, headers=org_a.headers)
    assert moved.status_code == 200
    assert moved.json()["project_id"] == str(mine.id)


# ---------------------------------------------------------------------------
# Manuscript + chapters
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_manuscript_round_trip(client, org_a):
    book = await _create_book(client, org_a, title="Round Trip", target_word_count=60000)
    await _create_chapter(client, org_a, book["id"], title="One", content="<p>Alpha beta</p><p>gamma</p>", order=1)
    await _create_chapter(client, org_a, book["id"], title="Two", content="delta", order=2)

    resp = await client.get(f"/api/v1/books/{book['id']}/manuscript", headers=org_a.headers)
    assert resp.status_code == 200
    data = resp.json()
    assert data["book_id"] == book["id"]
    assert data["title"] == "Round Trip"
    assert data["target_word_count"] == 60000
    assert [c["title"] for c in data["chapters"]] == ["One", "Two"]
    # HTML tags are not words, and adjacent paragraphs do not fuse.
    assert data["chapters"][0]["word_count"] == 3
    assert data["total_word_count"] == 4

    listed = (await client.get("/api/v1/books", headers=org_a.headers)).json()
    assert listed[0]["chapter_count"] == 2
    assert listed[0]["word_count"] == 4


@pytest.mark.asyncio
async def test_chapter_crud_is_persisted(client, db_session, org_a):
    book = await _create_book(client, org_a)
    chapter = await _create_chapter(client, org_a, book["id"], title="Draft", content="first words")
    cid = chapter["id"]

    got = await client.get(f"/api/v1/books/{book['id']}/manuscript/chapters/{cid}", headers=org_a.headers)
    assert got.status_code == 200
    assert got.json()["content"] == "first words"

    updated = await client.put(
        f"/api/v1/books/{book['id']}/manuscript/chapters/{cid}",
        json={"title": "Final", "content": "<p>one two three</p>"},
        headers=org_a.headers,
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["title"] == "Final"
    assert updated.json()["word_count"] == 3

    row = (await db_session.execute(select(Chapter).where(Chapter.id == uuid.UUID(cid)))).scalar_one()
    await db_session.refresh(row)
    assert row.title == "Final"
    assert row.content == "<p>one two three</p>"

    listed = await client.get(f"/api/v1/books/{book['id']}/manuscript/chapters", headers=org_a.headers)
    assert [c["id"] for c in listed.json()] == [cid]

    deleted = await client.delete(f"/api/v1/books/{book['id']}/manuscript/chapters/{cid}", headers=org_a.headers)
    assert deleted.status_code == 200
    assert (await client.get(f"/api/v1/books/{book['id']}/manuscript/chapters", headers=org_a.headers)).json() == []
    gone = await client.get(f"/api/v1/books/{book['id']}/manuscript/chapters/{cid}", headers=org_a.headers)
    assert gone.status_code == 404
    await db_session.refresh(row)
    assert row.deleted_at is not None

    # Deleting it again, or a chapter that never existed, is a 404, not "deleted".
    again = await client.delete(f"/api/v1/books/{book['id']}/manuscript/chapters/{uuid.uuid4()}", headers=org_a.headers)
    assert again.status_code == 404


@pytest.mark.asyncio
async def test_reorder_chapters(client, org_a):
    book = await _create_book(client, org_a)
    a = await _create_chapter(client, org_a, book["id"], title="A", order=1)
    b = await _create_chapter(client, org_a, book["id"], title="B", order=2)
    resp = await client.patch(
        f"/api/v1/books/{book['id']}/manuscript/chapters/reorder",
        json={"chapters": [{"chapter_id": a["id"], "order": 2}, {"chapter_id": b["id"], "order": 1}]},
        headers=org_a.headers,
    )
    assert resp.status_code == 200
    assert [c["title"] for c in resp.json()] == ["B", "A"]


@pytest.mark.asyncio
async def test_saving_a_chapter_keeps_a_restorable_version(client, db_session, org_a):
    book = await _create_book(client, org_a)
    chapter = await _create_chapter(client, org_a, book["id"], content="<p>the original text</p>")
    url = f"/api/v1/books/{book['id']}/manuscript/chapters/{chapter['id']}"

    await client.put(url, json={"content": "<p>a rewrite</p>"}, headers=org_a.headers)

    versions = await client.get(
        f"/api/v1/manuscripts/{book['id']}/chapters/{chapter['id']}/versions", headers=org_a.headers
    )
    assert versions.status_code == 200
    assert [v["content"] for v in versions.json()] == ["<p>the original text</p>"]
    stored = (await db_session.execute(select(ChapterVersion))).scalars().all()
    assert len(stored) == 1

    version_id = versions.json()[0]["id"]
    restored = await client.post(
        f"/api/v1/manuscripts/{book['id']}/chapters/{chapter['id']}/versions/{version_id}/restore",
        headers=org_a.headers,
    )
    assert restored.status_code == 200, restored.text
    assert restored.json()["content"] == "<p>the original text</p>"
    assert (await client.get(url, headers=org_a.headers)).json()["content"] == "<p>the original text</p>"


@pytest.mark.asyncio
async def test_chapter_readability_and_export_use_the_real_text(client, org_a):
    book = await _create_book(client, org_a, title="Exported")
    chapter = await _create_chapter(
        client, org_a, book["id"], content="<p>The cat sat on the mat. The dog ran far away.</p>"
    )

    score = await client.get(f"/api/v1/writing/readability/{chapter['id']}", headers=org_a.headers)
    assert score.status_code == 200
    assert score.json()["word_count"] == 11
    assert score.json()["reading_level"] != "N/A"

    exported = await client.post(
        f"/api/v1/manuscripts/{book['id']}/export", json={"format": "txt"}, headers=org_a.headers
    )
    assert exported.status_code == 200, exported.text
    url = exported.json()["download_url"]
    assert url.startswith("data:text/plain;base64,")
    assert "The cat sat on the mat" in base64.b64decode(url.split(",", 1)[1]).decode("utf-8")


# ---------------------------------------------------------------------------
# Tenant isolation and roles
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_another_org_gets_404_everywhere(client, org_a, org_b):
    book = await _create_book(client, org_a, title="A's secret book")
    chapter = await _create_chapter(client, org_a, book["id"], content="private")
    bid, cid = book["id"], chapter["id"]
    h = org_b.headers

    assert (await client.get("/api/v1/books", headers=h)).json() == []
    assert (await client.get("/api/v1/manuscripts", headers=h)).json() == []

    probes = [
        ("get", f"/api/v1/books/{bid}", None),
        ("patch", f"/api/v1/books/{bid}", {"title": "pwned"}),
        ("delete", f"/api/v1/books/{bid}", None),
        ("get", f"/api/v1/manuscripts/{bid}", None),
        ("patch", f"/api/v1/manuscripts/{bid}", {"title": "pwned"}),
        ("delete", f"/api/v1/manuscripts/{bid}", None),
        ("post", f"/api/v1/manuscripts/{bid}/export", {"format": "txt"}),
        ("get", f"/api/v1/books/{bid}/manuscript", None),
        ("get", f"/api/v1/books/{bid}/manuscript/chapters", None),
        ("post", f"/api/v1/books/{bid}/manuscript/chapters", {"title": "x"}),
        ("get", f"/api/v1/books/{bid}/manuscript/chapters/{cid}", None),
        ("put", f"/api/v1/books/{bid}/manuscript/chapters/{cid}", {"content": "pwned"}),
        ("delete", f"/api/v1/books/{bid}/manuscript/chapters/{cid}", None),
        ("patch", f"/api/v1/books/{bid}/manuscript/chapters/reorder", {"chapters": []}),
        ("get", f"/api/v1/manuscripts/{bid}/chapters/{cid}/versions", None),
        ("post", f"/api/v1/books/{bid}/manuscript/analyze", None),
        ("get", f"/api/v1/books/{bid}/manuscript/readability-score", None),
        ("get", f"/api/v1/writing/readability/{cid}", None),
        ("get", f"/api/v1/writing-sessions?book_id={bid}", None),
        ("post", "/api/v1/writing/sessions/start", {"manuscript_id": bid}),
    ]
    for method, url, body in probes:
        kwargs = {"headers": h}
        if body is not None:
            kwargs["json"] = body
        resp = await getattr(client, method)(url, **kwargs)
        assert resp.status_code == 404, f"{method.upper()} {url} -> {resp.status_code} {resp.text}"

    # Nothing changed for the owner.
    still = await client.get(f"/api/v1/books/{bid}/manuscript/chapters/{cid}", headers=org_a.headers)
    assert still.json()["content"] == "private"
    assert (await client.get(f"/api/v1/books/{bid}", headers=org_a.headers)).json()["title"] == "A's secret book"


@pytest.mark.asyncio
async def test_viewer_can_read_but_not_write(client, db_session, org_a):
    book = await _create_book(client, org_a)
    chapter = await _create_chapter(client, org_a, book["id"])
    viewer = await _viewer_headers(db_session, org_a)
    bid, cid = book["id"], chapter["id"]

    assert (await client.get("/api/v1/books", headers=viewer)).status_code == 200
    assert (await client.get(f"/api/v1/books/{bid}/manuscript", headers=viewer)).status_code == 200
    assert (await client.get(f"/api/v1/books/{bid}/manuscript/chapters/{cid}", headers=viewer)).status_code == 200

    writes = [
        ("post", "/api/v1/books", {"title": "nope"}),
        ("post", "/api/v1/manuscripts", {"title": "nope"}),
        ("patch", f"/api/v1/books/{bid}", {"title": "nope"}),
        ("delete", f"/api/v1/books/{bid}", None),
        ("post", f"/api/v1/books/{bid}/manuscript/chapters", {"title": "nope"}),
        ("put", f"/api/v1/books/{bid}/manuscript/chapters/{cid}", {"content": "nope"}),
        ("delete", f"/api/v1/books/{bid}/manuscript/chapters/{cid}", None),
        ("post", "/api/v1/writing/create-from-outline", {"title": "x", "outline": {"chapters": []}}),
    ]
    for method, url, body in writes:
        kwargs = {"headers": viewer}
        if body is not None:
            kwargs["json"] = body
        resp = await getattr(client, method)(url, **kwargs)
        assert resp.status_code == 403, f"{method.upper()} {url} -> {resp.status_code}"


# ---------------------------------------------------------------------------
# Sessions, analytics, outline scaffold
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_session_start_end_list_and_analytics(client, org_a, org_b):
    book = await _create_book(client, org_a, title="Session Book")
    chapter = await _create_chapter(client, org_a, book["id"], title="Ch")

    started = await client.post(
        "/api/v1/writing/sessions/start",
        json={"manuscript_id": book["id"], "chapter_id": chapter["id"]},
        headers=org_a.headers,
    )
    assert started.status_code == 201, started.text
    sid = started.json()["session_id"]

    # Another org cannot end it.
    foreign = await client.patch(
        f"/api/v1/writing/sessions/{sid}/end", json={"words_written": 1, "duration_seconds": 1}, headers=org_b.headers
    )
    assert foreign.status_code == 404

    ended = await client.patch(
        f"/api/v1/writing/sessions/{sid}/end",
        json={"words_written": 600, "duration_seconds": 1200},
        headers=org_a.headers,
    )
    assert ended.status_code == 200, ended.text
    assert ended.json()["words_written"] == 600

    sessions = (await client.get("/api/v1/writing-sessions", headers=org_a.headers)).json()
    assert len(sessions) == 1
    assert sessions[0]["book_title"] == "Session Book"
    assert sessions[0]["chapter_title"] == "Ch"
    assert sessions[0]["duration_minutes"] == 20
    assert (await client.get("/api/v1/writing-sessions", headers=org_b.headers)).json() == []

    analytics = await client.get("/api/v1/writing/analytics?period=7d", headers=org_a.headers)
    assert analytics.status_code == 200
    data = analytics.json()
    assert data["total_words"] == 600
    assert data["sessions_count"] == 1
    assert data["avg_wpm"] == 30.0
    assert data["streak"] == 1
    assert data["by_manuscript"][0]["title"] == "Session Book"
    assert data["by_manuscript"][0]["pct"] == 100.0
    assert len(data["daily_data"]) == 1
    assert (await client.get("/api/v1/writing/analytics", headers=org_b.headers)).json()["total_words"] == 0
    assert (await client.get("/api/v1/writing/analytics?period=bogus", headers=org_a.headers)).status_code == 422


@pytest.mark.asyncio
async def test_create_from_outline_scaffolds_a_book(client, org_a):
    resp = await client.post(
        "/api/v1/writing/create-from-outline",
        json={
            "title": "Outlined",
            "outline": {
                "chapters": [
                    {"title": "Opening", "summary": "s1", "target_words": 3000, "key_points": ["a"]},
                    {"title": "Middle", "summary": "s2", "target_words": 4000, "key_points": []},
                ]
            },
        },
        headers=org_a.headers,
    )
    assert resp.status_code == 201, resp.text
    data = resp.json()
    assert data["title"] == "Outlined"
    assert [c["title"] for c in data["chapters"]] == ["Opening", "Middle"]
    assert data["chapters"][1]["target_word_count"] == 4000
    assert data["target_word_count"] == 7000
    listed = (await client.get("/api/v1/books", headers=org_a.headers)).json()
    assert [b["title"] for b in listed] == ["Outlined"]


# ---------------------------------------------------------------------------
# AI routes: a clear 503, never fixture text
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_ai_routes_return_503_without_a_provider(client, org_a, monkeypatch):
    from app.modules.ai_writing import generator

    monkeypatch.setattr(generator.settings, "ANTHROPIC_API_KEY", "")
    monkeypatch.setattr(generator.settings, "OPENAI_API_KEY", "YOUR_OPENAI_API_KEY_HERE")
    book = await _create_book(client, org_a)

    calls = [
        ("/api/v1/writing/generate-outline", {"title": "T", "genre": "Fiction", "chapter_count": 5}),
        ("/api/v1/writing/generate", {"manuscript_id": book["id"], "action": "write", "instruction": "go"}),
        ("/api/v1/writing/outline/generate", {"book_title": "T", "genre": "Fiction"}),
        (f"/api/v1/books/{book['id']}/outline/generate", {"genre": "Fiction"}),
        (
            "/api/v1/generate",
            {"generation_type": "blurb", "project_id": str(uuid.uuid4()), "instructions": "x", "stream": True},
        ),
        (
            "/api/v1/generate",
            {"generation_type": "blurb", "project_id": str(uuid.uuid4()), "instructions": "x", "stream": False},
        ),
    ]
    for url, body in calls:
        resp = await client.post(url, json=body, headers=org_a.headers)
        assert resp.status_code == 503, f"{url} -> {resp.status_code} {resp.text}"
        assert "LLM provider" in resp.text


def test_router_has_no_stub_routes_left():
    source = ROUTER.read_text(encoding="utf-8")
    assert "stub" not in source.lower()
    for fixture_title in ("The Art of Self-Publishing", "Midnight in the Garden of Words", "Marketing for Authors"):
        assert fixture_title not in source
    assert "session-001" not in source


# ---------------------------------------------------------------------------
# Projects: the contract the frontend projects hooks now use
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_projects_accept_type_and_list_their_books(client, org_a, org_b):
    created = await client.post("/api/v1/projects/", json={"title": "Saga", "type": "series"}, headers=org_a.headers)
    assert created.status_code == 201, created.text
    project = created.json()
    assert project["project_type"] == "series"
    assert project["books"] == []

    book = await _create_book(client, org_a, title="Saga Book One", project_id=project["id"])
    assert book["project_id"] == project["id"]

    listed = (await client.get("/api/v1/projects/", headers=org_a.headers)).json()["projects"]
    saga = next(p for p in listed if p["id"] == project["id"])
    assert [b["title"] for b in saga["books"]] == ["Saga Book One"]

    detail = (await client.get(f"/api/v1/projects/{project['id']}", headers=org_a.headers)).json()
    assert [b["id"] for b in detail["books"]] == [book["id"]]

    updated = await client.patch(
        f"/api/v1/projects/{project['id']}", json={"type": "course", "status": "active"}, headers=org_a.headers
    )
    assert updated.status_code == 200, updated.text
    assert updated.json()["project_type"] == "course"
    assert updated.json()["status"] == "active"

    # A status the enum does not have is a 422, not a 500.
    bad = await client.patch(f"/api/v1/projects/{project['id']}", json={"status": "planning"}, headers=org_a.headers)
    assert bad.status_code == 422

    # Another org cannot file a book under this project.
    foreign = await client.post(
        "/api/v1/books", json={"title": "Intruder", "project_id": project["id"]}, headers=org_b.headers
    )
    assert foreign.status_code == 404
