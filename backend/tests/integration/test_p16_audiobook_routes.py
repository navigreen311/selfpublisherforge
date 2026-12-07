"""P-16: the audiobook studio's calls reach real routes, honestly.

* Every call the frontend audiobook module makes maps to a mounted route
  (pause/resume and the wizard used to sit at /projects/projects/..., and the
  cost estimate did not exist).
* Pause/resume and the cost estimate work on real data and are org-scoped.
* ACX validation with a missing audio file is "not validated", never passed
  (it returned ``passed: True, _mock: True`` before).
* Approving a chapter twice counts it once.
* System voices are offered to every org again under the tenant guard, while
  another org's private voice stays hidden.
* Two-org negatives on every audiobook route the studio uses.

Real tokens from the ``org_a`` / ``org_b`` fixtures, so the app's own auth runs.
"""

from __future__ import annotations

import uuid

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("tenant_bypass")]

API = "/api/v1"


# ---------------------------------------------------------------------------
# Seed helpers
# ---------------------------------------------------------------------------


async def _seed_book(db: AsyncSession, org_id: uuid.UUID):
    from app.models.project import Book, Project, ProjectType

    project = Project(id=uuid.uuid4(), org_id=org_id, title="P", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title="A's book")
    db.add(book)
    await db.flush()
    return book


async def _seed_voice(db: AsyncSession, org_id: uuid.UUID, *, price=None, system=False, name="Narrator"):
    from app.models.audiobook import AudiobookVoice

    voice = AudiobookVoice(
        id=uuid.uuid4(),
        org_id=org_id,
        name=name,
        provider="elevenlabs",
        voice_type="narrator",
        cost_per_minute=price,
        is_system_voice=system,
        active=True,
    )
    db.add(voice)
    await db.flush()
    return voice


async def _seed_project(
    db: AsyncSession,
    org_id: uuid.UUID,
    *,
    status: str = "draft",
    voice_id=None,
    chapters: list[dict] | None = None,
):
    from app.models.audiobook import AudiobookChapter, AudiobookProject

    book = await _seed_book(db, org_id)
    project = AudiobookProject(
        id=uuid.uuid4(),
        org_id=org_id,
        book_id=book.id,
        title="A's audiobook",
        status=status,
        narrator_voice_id=voice_id,
        total_chapters=len(chapters or [{}]),
        metadata_={},
    )
    db.add(project)
    await db.flush()
    rows = []
    for i, spec in enumerate(chapters or [{}], start=1):
        ch = AudiobookChapter(
            id=uuid.uuid4(),
            audiobook_project_id=project.id,
            chapter_number=i,
            source_text=spec.get("text", "Once upon a time."),
            word_count=spec.get("words", 4),
            status=spec.get("status", "pending"),
            audio_url=spec.get("audio_url"),
        )
        db.add(ch)
        rows.append(ch)
    await db.flush()
    await db.commit()
    return project, rows


@pytest.fixture
def recorded_delays(monkeypatch):
    """Record generate_chapter_audio.delay calls instead of running TTS."""
    from app.tasks import audiobook_tasks

    calls: list[tuple[tuple, dict]] = []

    class _Result:
        id = "celery-task-id"

    def _delay(*args, **kwargs):
        calls.append((args, kwargs))
        return _Result()

    monkeypatch.setattr(audiobook_tasks.generate_chapter_audio, "delay", _delay)
    return calls


# ---------------------------------------------------------------------------
# Every frontend call maps to a mounted route
# ---------------------------------------------------------------------------

# (method, path) exactly as frontend/src/modules/audiobook/hooks.ts builds
# them, with ids replaced by the route's parameter names. Kept in step with
# frontend/src/modules/audiobook/__tests__/p16-hooks-routes.test.tsx.
FRONTEND_AUDIOBOOK_CALLS = [
    ("GET", "/api/v1/audiobooks/stats"),
    ("GET", "/api/v1/audiobooks/projects/"),
    ("POST", "/api/v1/audiobooks/projects/"),
    ("POST", "/api/v1/audiobooks/projects/create-from-wizard"),
    ("GET", "/api/v1/audiobooks/projects/{project_id}"),
    ("PATCH", "/api/v1/audiobooks/projects/{project_id}"),
    ("DELETE", "/api/v1/audiobooks/projects/{project_id}"),
    ("PATCH", "/api/v1/audiobooks/projects/{project_id}/pause"),
    ("PATCH", "/api/v1/audiobooks/projects/{project_id}/resume"),
    ("GET", "/api/v1/audiobooks/projects/{project_id}/cost-estimate"),
    ("POST", "/api/v1/audiobooks/projects/{project_id}/master"),
    ("POST", "/api/v1/audiobooks/projects/{project_id}/validate"),
    ("GET", "/api/v1/audiobooks/voices"),
    ("POST", "/api/v1/audiobooks/voices/preview"),
    ("POST", "/api/v1/audiobooks/{project_id}/generate-all"),
    ("POST", "/api/v1/audiobooks/{project_id}/chapters/{chapter_id}/generate"),
    ("POST", "/api/v1/audiobooks/{project_id}/chapters/{chapter_id}/regenerate"),
    ("PATCH", "/api/v1/audiobooks/{project_id}/chapters/{chapter_id}/approve"),
    ("GET", "/api/v1/audiobooks/pronunciation"),
    ("POST", "/api/v1/audiobooks/pronunciation"),
]


def _flat_routes(routes, prefix: str = ""):
    from fastapi.routing import APIRoute

    for r in routes:
        if isinstance(r, APIRoute):
            yield prefix + r.path, r
        elif hasattr(r, "original_router"):
            yield from _flat_routes(r.original_router.routes, prefix + r.include_context.prefix)


def _mounted_routes() -> set[tuple[str, str]]:
    from app.main import create_app

    out: set[tuple[str, str]] = set()
    for path, route in _flat_routes(create_app().routes):
        for method in route.methods or ():
            out.add((method, path))
    return out


async def test_every_frontend_audiobook_call_is_a_mounted_route():
    mounted = _mounted_routes()
    missing = [f"{m} {p}" for m, p in FRONTEND_AUDIOBOOK_CALLS if (m, p) not in mounted]
    assert missing == [], f"called by the studio but not mounted: {missing}"


async def test_double_prefixed_routes_are_gone():
    routes = _mounted_routes()
    assert not any("/projects/projects/" in path for _m, path in routes)


# ---------------------------------------------------------------------------
# Pause / resume
# ---------------------------------------------------------------------------


async def test_pause_and_resume_round_trip(client: AsyncClient, db_session: AsyncSession, org_a):
    project, _ = await _seed_project(db_session, org_a.org_id, status="generating")
    base = f"{API}/audiobooks/projects/{project.id}"

    r = await client.patch(f"{base}/pause", headers=org_a.headers)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "draft"

    r = await client.patch(f"{base}/resume", headers=org_a.headers)
    assert r.status_code == 200, r.text
    assert r.json()["status"] == "generating"


async def test_pause_resume_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    from app.models.audiobook import AudiobookProject

    project, _ = await _seed_project(db_session, org_a.org_id, status="generating")
    project_id = project.id
    base = f"{API}/audiobooks/projects/{project_id}"
    assert (await client.patch(f"{base}/pause", headers=org_b.headers)).status_code == 404
    assert (await client.patch(f"{base}/resume", headers=org_b.headers)).status_code == 404

    db_session.expire_all()
    row = (await db_session.execute(select(AudiobookProject).where(AudiobookProject.id == project_id))).scalar_one()
    assert row.status == "generating"

    # The owner can still pause it.
    r = await client.patch(f"{base}/pause", headers=org_a.headers)
    assert r.status_code == 200, r.text


# ---------------------------------------------------------------------------
# Cost estimate
# ---------------------------------------------------------------------------


async def test_cost_estimate_from_word_counts_and_voice_price(client: AsyncClient, db_session: AsyncSession, org_a):
    voice = await _seed_voice(db_session, org_a.org_id, price=0.5)
    project, chapters = await _seed_project(
        db_session,
        org_a.org_id,
        voice_id=voice.id,
        chapters=[{"words": 1550}, {"words": 3100}],
    )

    r = await client.get(f"{API}/audiobooks/projects/{project.id}/cost-estimate", headers=org_a.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total_word_count"] == 4650
    assert body["words_per_minute"] == 155
    assert body["estimated_duration_minutes"] == 30.0
    assert body["cost_per_minute"] == 0.5
    assert body["total_cost_usd"] == 15.0
    assert [c["cost_usd"] for c in body["per_chapter"]] == [5.0, 10.0]
    assert body["note"] is None


async def test_cost_estimate_without_a_price_says_so(client: AsyncClient, db_session: AsyncSession, org_a):
    voice = await _seed_voice(db_session, org_a.org_id, price=None, name="Unpriced")
    project, _ = await _seed_project(db_session, org_a.org_id, voice_id=voice.id, chapters=[{"words": 155}])

    r = await client.get(f"{API}/audiobooks/projects/{project.id}/cost-estimate", headers=org_a.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["estimated_duration_minutes"] == 1.0
    assert body["total_cost_usd"] is None
    assert "no per-minute price" in body["note"]


async def test_cost_estimate_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    project, _ = await _seed_project(db_session, org_a.org_id)
    url = f"{API}/audiobooks/projects/{project.id}/cost-estimate"
    assert (await client.get(url, headers=org_b.headers)).status_code == 404
    assert (await client.get(url, headers=org_a.headers)).status_code == 200


# ---------------------------------------------------------------------------
# ACX validation is honest
# ---------------------------------------------------------------------------


async def test_acx_validation_missing_file_is_not_passed(client: AsyncClient, db_session: AsyncSession, org_a):
    missing = f"s3:///nonexistent-p16/{uuid.uuid4()}.mp3"
    project, chapters = await _seed_project(
        db_session,
        org_a.org_id,
        chapters=[{"status": "review", "audio_url": missing}],
    )

    r = await client.post(f"{API}/audiobooks/projects/{project.id}/validate", headers=org_a.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passed"] is False
    assert body["validated"] is False
    (chapter,) = body["chapters"]
    assert chapter["passed"] is False
    assert chapter["validated"] is False
    assert chapter["status"] == "not_validated"
    assert "_mock" not in chapter
    assert body["summary"]["not_validated"] == 1
    assert body["summary"]["passed"] == 0


async def test_acx_validation_no_audio_is_not_passed(client: AsyncClient, db_session: AsyncSession, org_a):
    project, _ = await _seed_project(db_session, org_a.org_id, chapters=[{"status": "pending"}])
    r = await client.post(f"{API}/audiobooks/projects/{project.id}/validate", headers=org_a.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["passed"] is False
    assert body["chapters"][0]["status"] == "no_audio"


async def test_acx_validation_measured_file_reports_failed_checks(
    client: AsyncClient, db_session: AsyncSession, org_a, monkeypatch, tmp_path
):
    """A readable file is measured; failing checks become readable issues."""
    import importlib
    from types import SimpleNamespace

    # Resolve through sys.modules, which is what service_mastering imports from
    # at call time (other suites reload voiceforge modules under xdist).
    audio_processor = importlib.import_module("app.services.voiceforge.audio_processor")

    audio = tmp_path / "ch1.wav"
    audio.write_bytes(b"RIFF")

    def _fake_validate(self, path):
        assert str(path) == str(audio)
        return SimpleNamespace(
            overall_pass=False,
            checks=[
                {"name": "Format (MP3)", "passed": False, "actual": "wav", "expected": "mp3"},
                {"name": "Channels (Mono)", "passed": True, "actual": "1", "expected": "1"},
            ],
        )

    monkeypatch.setattr(audio_processor.AudioProcessor, "validate_acx", _fake_validate)
    project, _ = await _seed_project(
        db_session, org_a.org_id, chapters=[{"status": "review", "audio_url": f"s3://{audio}"}]
    )

    r = await client.post(f"{API}/audiobooks/projects/{project.id}/validate", headers=org_a.headers)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["validated"] is True
    assert body["passed"] is False
    chapter = body["chapters"][0]
    assert chapter["status"] == "failed"
    assert chapter["issues"] == ["Format (MP3): measured wav, ACX requires mp3."]


async def test_acx_validation_other_org_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    project, _ = await _seed_project(db_session, org_a.org_id, chapters=[{"status": "pending"}])
    url = f"{API}/audiobooks/projects/{project.id}/validate"
    assert (await client.post(url, headers=org_b.headers)).status_code == 404
    r = await client.post(url, headers=org_a.headers)
    assert r.status_code == 200
    assert r.json()["validated"] is False


# ---------------------------------------------------------------------------
# Generation routes the studio calls
# ---------------------------------------------------------------------------


async def test_generate_chapter_passes_org_to_the_task(
    client: AsyncClient, db_session: AsyncSession, org_a, recorded_delays
):
    project, (chapter,) = await _seed_project(db_session, org_a.org_id)
    r = await client.post(
        f"{API}/audiobooks/{project.id}/chapters/{chapter.id}/generate",
        headers=org_a.headers,
    )
    assert r.status_code == 202, r.text
    (args, kwargs) = recorded_delays[-1]
    assert args[1] == str(chapter.id)
    assert kwargs["org_id"] == str(org_a.org_id)


async def test_generate_all_passes_org_to_every_task(
    client: AsyncClient, db_session: AsyncSession, org_a, recorded_delays
):
    project, chapters = await _seed_project(db_session, org_a.org_id, chapters=[{}, {}])
    r = await client.post(f"{API}/audiobooks/{project.id}/generate-all", headers=org_a.headers)
    assert r.status_code == 202, r.text
    assert r.json()["queued_count"] == 2
    assert [kw["org_id"] for _a, kw in recorded_delays] == [str(org_a.org_id)] * 2


async def test_approve_twice_counts_once(client: AsyncClient, db_session: AsyncSession, org_a):
    from app.models.audiobook import AudiobookProject

    project, (chapter, _other) = await _seed_project(
        db_session,
        org_a.org_id,
        chapters=[{"status": "review", "audio_url": "s3:///x.mp3"}, {}],
    )
    project_id = project.id
    url = f"{API}/audiobooks/{project_id}/chapters/{chapter.id}/approve"
    for _ in range(2):
        r = await client.patch(url, json={"approved": True}, headers=org_a.headers)
        assert r.status_code == 200, r.text
        assert r.json()["status"] == "approved"

    db_session.expire_all()
    row = (await db_session.execute(select(AudiobookProject).where(AudiobookProject.id == project_id))).scalar_one()
    assert row.completed_chapters == 1


async def test_generation_routes_other_org_404(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b, recorded_delays
):
    from app.models.audiobook import AudiobookChapter

    project, (chapter,) = await _seed_project(
        db_session, org_a.org_id, chapters=[{"status": "review", "audio_url": "s3:///x.mp3"}]
    )
    chapter_id, project_id, org_a_id = chapter.id, project.id, org_a.org_id
    base = f"{API}/audiobooks/{project_id}"
    responses = [
        await client.post(f"{base}/chapters/{chapter.id}/generate", headers=org_b.headers),
        await client.post(f"{base}/chapters/{chapter.id}/regenerate", headers=org_b.headers),
        await client.post(f"{base}/generate-all", headers=org_b.headers),
        await client.patch(f"{base}/chapters/{chapter.id}/approve", json={"approved": True}, headers=org_b.headers),
        await client.post(f"{API}/audiobooks/projects/{project_id}/master", json={}, headers=org_b.headers),
    ]
    assert [r.status_code for r in responses] == [404] * len(responses)
    assert recorded_delays == []

    db_session.expire_all()
    row = (await db_session.execute(select(AudiobookChapter).where(AudiobookChapter.id == chapter_id))).scalar_one()
    assert row.status == "review"

    # The owner's regenerate goes through and queues for org A.
    r = await client.post(f"{base}/chapters/{chapter_id}/regenerate", headers=org_a.headers)
    assert r.status_code == 202, r.text
    assert recorded_delays[-1][1] == {"org_id": str(org_a_id)}


async def test_wizard_create_with_other_orgs_manuscript_is_404(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b
):
    from app.models.content import ContentType, Manuscript

    book = await _seed_book(db_session, org_a.org_id)
    manuscript = Manuscript(id=uuid.uuid4(), book_id=book.id, content_type=ContentType.FICTION)
    db_session.add(manuscript)
    await db_session.commit()

    r = await client.post(
        f"{API}/audiobooks/projects/create-from-wizard",
        json={"manuscript_id": str(manuscript.id), "voice_id": str(uuid.uuid4()), "tier": "standard"},
        headers=org_b.headers,
    )
    assert r.status_code == 404


async def test_create_with_other_orgs_book_is_404(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    book = await _seed_book(db_session, org_a.org_id)
    await db_session.commit()
    r = await client.post(f"{API}/audiobooks/projects/", json={"book_id": str(book.id)}, headers=org_b.headers)
    assert r.status_code == 404


# ---------------------------------------------------------------------------
# Voices: system voices shared, private voices not
# ---------------------------------------------------------------------------


async def test_system_voices_are_listed_for_every_org(client: AsyncClient, db_session: AsyncSession, org_a, org_b):
    system = await _seed_voice(db_session, org_b.org_id, system=True, name="Shared System Voice")
    private = await _seed_voice(db_session, org_b.org_id, system=False, name="B Private Voice")
    own = await _seed_voice(db_session, org_a.org_id, system=False, name="A Own Voice")
    await db_session.commit()

    r = await client.get(f"{API}/audiobooks/voices", headers=org_a.headers)
    assert r.status_code == 200, r.text
    ids = {v["id"] for v in r.json()["items"]}
    assert str(system.id) in ids
    assert str(own.id) in ids
    assert str(private.id) not in ids

    r = await client.get(f"{API}/audiobooks/voices/{private.id}", headers=org_a.headers)
    assert r.status_code == 404
    r = await client.get(f"{API}/audiobooks/voices/{system.id}", headers=org_a.headers)
    assert r.status_code == 200
