"""Q-02: audiobook export runs, and chapter audio lives in real storage.

Before Q-02 ``POST /audiobooks/projects/{id}/export`` wrote a QUEUED
AudiobookExport that nothing ever processed (and keyed on a table no studio
project ever created a row in), the download route echoed ``file_url`` back
as if it were a signed link, and the generation worker recorded chapter audio
as ``s3://<worker-local path>`` placeholders.

These tests run the real routes, the real Celery task (eager) and real WAV
audio through pydub, with an in-memory stand-in for the platform storage
(``publishing_ops.storage.set_export_storage``), two orgs.
"""

from __future__ import annotations

import asyncio
import io
import math
import struct
import uuid
import wave
from pathlib import Path
from types import SimpleNamespace

import pytest
from httpx import AsyncClient
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.modules.publishing_ops import storage as platform_storage
from app.modules.publishing_ops.storage import ExportStorageError
from app.tasks.reliability import InMemoryRedis, set_task_redis
from tests.conftest import TestingSessionLocal

API = "/api/v1/audiobooks/projects"

pytestmark = pytest.mark.asyncio


# ---------------------------------------------------------------------------
# Fakes and seeds
# ---------------------------------------------------------------------------


class FakeStorage:
    """In-memory stand-in for the platform S3 bucket (put / get / signed link)."""

    def __init__(self, *, fail_put: bool = False) -> None:
        self.fail_put = fail_put
        self.objects: dict[str, tuple[bytes, str]] = {}
        self.puts: list[str] = []

    def put(self, key: str, data: bytes, content_type: str) -> None:
        if self.fail_put:
            raise ExportStorageError("bucket unreachable")
        self.puts.append(key)
        self.objects[key] = (data, content_type)

    def get(self, key: str) -> bytes:
        if key not in self.objects:
            raise ExportStorageError(f"no such key {key}")
        return self.objects[key][0]

    def download_url(self, key: str, filename: str, expires_in: int = 900) -> str:
        assert key in self.objects, "signed a link to an object that was never stored"
        return f"https://signed.example/{key}?filename={filename}&expires={expires_in}"


@pytest.fixture
def storage():
    fake = FakeStorage()
    platform_storage.set_export_storage(fake)
    yield fake
    platform_storage.set_export_storage(None)


@pytest.fixture
def task_db(monkeypatch):
    """Point the audiobook tasks' session maker at the test database."""
    monkeypatch.setattr("app.tasks.audiobook_tasks.async_session", TestingSessionLocal)
    monkeypatch.setattr("app.tasks.audiobook_tasks._publish_event", lambda *a, **k: None)


@pytest.fixture(autouse=True)
def _fresh_task_state():
    previous = set_task_redis(InMemoryRedis())
    yield
    set_task_redis(previous)


def _wav_bytes(seconds: float, freq: float = 440.0, rate: int = 8000) -> bytes:
    frames = int(seconds * rate)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as w:
        w.setnchannels(1)
        w.setsampwidth(2)
        w.setframerate(rate)
        w.writeframes(
            b"".join(struct.pack("<h", int(8000 * math.sin(2 * math.pi * freq * i / rate))) for i in range(frames))
        )
    return buf.getvalue()


def _wav_seconds(data: bytes) -> float:
    with wave.open(io.BytesIO(data), "rb") as w:
        return w.getnframes() / w.getframerate()


async def _seed_project(db: AsyncSession, org_id: uuid.UUID, chapters: list[dict]):
    from app.models.audiobook import AudiobookChapter, AudiobookProject
    from app.models.project import Book, Project, ProjectType

    project = Project(id=uuid.uuid4(), org_id=org_id, title="Project", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title="The Long Road")
    db.add(book)
    await db.flush()
    ab = AudiobookProject(id=uuid.uuid4(), org_id=org_id, book_id=book.id, title="The Long Road", metadata_={})
    db.add(ab)
    await db.flush()
    rows = []
    for i, spec in enumerate(chapters, start=1):
        ch = AudiobookChapter(
            id=uuid.uuid4(),
            audiobook_project_id=ab.id,
            chapter_number=i,
            source_text="Once upon a time.",
            status=spec.get("status", "approved"),
            audio_url=spec.get("audio_url"),
        )
        db.add(ch)
        rows.append(ch)
    await db.commit()
    return ab, rows


async def _seed_stored_project(db, storage: FakeStorage, org_id, seconds=(0.5, 0.25)):
    """A project whose approved chapters' audio is in storage under real keys."""
    from app.modules.audiobook import storage as ab_storage

    ab, chapters = await _seed_project(db, org_id, [{"status": "approved"} for _ in seconds])
    for ch, secs in zip(chapters, seconds, strict=True):
        key = ab_storage.chapter_audio_key(org_id, ab.id, ch.id, "wav")
        storage.objects[key] = (_wav_bytes(secs), "audio/wav")
        ch.audio_url = key
    await db.commit()
    return ab, chapters


async def _exports(db: AsyncSession, audiobook_id):
    from app.modules.audiobook.models import AudiobookExport

    stmt = (
        select(AudiobookExport)
        .where(AudiobookExport.audiobook_id == audiobook_id)
        .execution_options(populate_existing=True)
    )
    return list((await db.execute(stmt)).scalars().all())


# ---------------------------------------------------------------------------
# QUEUED -> COMPLETED with a downloadable object
# ---------------------------------------------------------------------------


async def test_export_completes_with_a_stored_downloadable_file(
    client: AsyncClient, db_session: AsyncSession, org_a, celery_eager, storage, task_db, tenant_bypass
):
    ab, _ = await _seed_stored_project(db_session, storage, org_a.org_id, seconds=(0.5, 0.25))

    resp = await client.post(f"{API}/{ab.id}/export", json={"format": "wav"}, headers=org_a.headers)
    assert resp.status_code == 202, resp.text
    body = resp.json()
    assert body["status"] == "completed", body
    assert body["audiobook_id"] == str(ab.id)

    [export] = await _exports(db_session, ab.id)
    assert export.status.value == "completed"
    assert export.error_message is None
    assert export.celery_task_id
    expected_key = f"audiobooks/{org_a.org_id}/{ab.id}/exports/{export.id}.wav"
    assert export.file_url == expected_key  # a storage key, not a local path
    data, content_type = storage.objects[expected_key]
    assert content_type == "audio/wav"
    assert export.file_size_bytes == len(data)
    # The two chapters, concatenated in order: 0.5 s + 0.25 s.
    assert _wav_seconds(data) == pytest.approx(0.75, abs=0.01)

    status_resp = await client.get(f"{API}/{ab.id}/exports/{export.id}", headers=org_a.headers)
    assert status_resp.status_code == 200
    assert status_resp.json()["status"] == "completed"

    dl = await client.get(f"{API}/{ab.id}/exports/{export.id}/download", headers=org_a.headers)
    assert dl.status_code == 200, dl.text
    assert dl.json()["download_url"].startswith(f"https://signed.example/{expected_key}")
    assert dl.json()["file_size_bytes"] == len(data)


async def test_org_b_cannot_download_or_start_org_a_export(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b, celery_eager, storage, task_db, tenant_bypass
):
    ab, _ = await _seed_stored_project(db_session, storage, org_a.org_id)
    resp = await client.post(f"{API}/{ab.id}/export", json={"format": "wav"}, headers=org_a.headers)
    export_id = resp.json()["id"]

    other = await client.get(f"{API}/{ab.id}/exports/{export_id}/download", headers=org_b.headers)
    assert other.status_code == 404
    assert (await client.get(f"{API}/{ab.id}/exports/{export_id}", headers=org_b.headers)).status_code == 404
    assert (await client.get(f"{API}/{ab.id}/exports", headers=org_b.headers)).status_code == 404
    start = await client.post(f"{API}/{ab.id}/export", json={"format": "wav"}, headers=org_b.headers)
    assert start.status_code == 404
    assert len(await _exports(db_session, ab.id)) == 1


async def test_task_for_another_org_does_nothing(db_session, org_a, org_b, storage, task_db, tenant_bypass):
    from app.modules.audiobook import service_export
    from app.tasks.audiobook_tasks import export_audiobook

    ab, _ = await _seed_stored_project(db_session, storage, org_a.org_id)
    audiobook = await service_export.resolve_audiobook_for_export(db_session, ab.id, org_a.org_id)
    export = await service_export.create_export(db_session, audiobook.id, "wav", "generic")
    await db_session.commit()

    out = export_audiobook.apply(args=[str(export.id)], kwargs={"org_id": str(org_b.org_id)}).get()
    assert out["status"] == "not_found"
    assert storage.puts == []
    [row] = await _exports(db_session, ab.id)
    assert row.status.value == "queued"


# ---------------------------------------------------------------------------
# Failure paths end FAILED, with a message, and store nothing
# ---------------------------------------------------------------------------


async def test_legacy_placeholder_audio_fails_the_export_clearly(
    client: AsyncClient, db_session: AsyncSession, org_a, celery_eager, storage, task_db, tenant_bypass
):
    missing = f"s3:///nonexistent-q02/{uuid.uuid4()}.mp3"
    ab, _ = await _seed_project(db_session, org_a.org_id, [{"status": "approved", "audio_url": missing}])

    resp = await client.post(f"{API}/{ab.id}/export", json={"format": "mp3"}, headers=org_a.headers)
    assert resp.status_code == 202, resp.text
    [export] = await _exports(db_session, ab.id)
    assert export.status.value == "failed"
    assert "older version" in export.error_message and "Regenerate" in export.error_message
    assert export.file_url is None
    assert storage.puts == []

    dl = await client.get(f"{API}/{ab.id}/exports/{export.id}/download", headers=org_a.headers)
    assert dl.status_code == 409


async def test_unapproved_chapters_fail_the_export(
    client: AsyncClient, db_session: AsyncSession, org_a, celery_eager, storage, task_db, tenant_bypass
):
    ab, _ = await _seed_project(db_session, org_a.org_id, [{"status": "approved", "audio_url": None}, {}])
    await client.post(f"{API}/{ab.id}/export", json={"format": "wav"}, headers=org_a.headers)
    [export] = await _exports(db_session, ab.id)
    assert export.status.value == "failed"
    assert "chapter(s) 1, 2" in export.error_message
    assert storage.puts == []


async def test_storage_failure_on_last_attempt_ends_failed(db_session, org_a, storage, task_db, tenant_bypass):
    from app.modules.audiobook import service_export
    from app.tasks.audiobook_tasks import export_audiobook

    ab, _ = await _seed_stored_project(db_session, storage, org_a.org_id)
    audiobook = await service_export.resolve_audiobook_for_export(db_session, ab.id, org_a.org_id)
    export = await service_export.create_export(db_session, audiobook.id, "wav", "generic")
    await db_session.commit()
    storage.fail_put = True

    out = export_audiobook.apply(
        args=[str(export.id)], kwargs={"org_id": str(org_a.org_id)}, retries=export_audiobook.max_retries
    ).get()
    assert out["status"] == "failed"
    [row] = await _exports(db_session, ab.id)
    assert row.status.value == "failed"
    assert "storage was unavailable" in row.error_message
    assert row.file_url is None


async def test_legacy_export_row_download_is_a_clear_error(
    client: AsyncClient, db_session: AsyncSession, org_a, storage, tenant_bypass
):
    from app.modules.audiobook import service_export
    from app.modules.audiobook.models import ExportStatus

    ab, _ = await _seed_project(db_session, org_a.org_id, [{}])
    audiobook = await service_export.resolve_audiobook_for_export(db_session, ab.id, org_a.org_id)
    export = await service_export.create_export(db_session, audiobook.id, "mp3", "generic")
    export.status = ExportStatus.COMPLETED
    export.file_url = "s3:///tmp/old-export.mp3"
    await db_session.commit()

    dl = await client.get(f"{API}/{ab.id}/exports/{export.id}/download", headers=org_a.headers)
    assert dl.status_code == 409
    assert "older version" in dl.json()["detail"] or "older version" in dl.text


# ---------------------------------------------------------------------------
# Redelivery does not rebuild or re-upload
# ---------------------------------------------------------------------------


async def test_redelivery_does_not_reupload(db_session, org_a, storage, task_db, tenant_bypass):
    from app.modules.audiobook import service_export
    from app.tasks.audiobook_tasks import export_audiobook

    ab, _ = await _seed_stored_project(db_session, storage, org_a.org_id)
    audiobook = await service_export.resolve_audiobook_for_export(db_session, ab.id, org_a.org_id)
    export = await service_export.create_export(db_session, audiobook.id, "wav", "generic")
    await db_session.commit()
    args, kwargs = [str(export.id)], {"org_id": str(org_a.org_id)}

    first = export_audiobook.apply(args=args, kwargs=kwargs, task_id="msg-1").get()
    second = export_audiobook.apply(args=args, kwargs=kwargs, task_id="msg-1").get()  # same message again
    assert first["status"] == "completed"
    assert second["status"] == "duplicate_delivery"
    assert len(storage.puts) == 1

    third = export_audiobook.apply(args=args, kwargs=kwargs, task_id="msg-2").get()  # enqueued again
    assert third["status"] == "completed" and third["skipped"] is True
    assert len(storage.puts) == 1
    [row] = await _exports(db_session, ab.id)
    assert row.celery_task_id == "msg-1"


# ---------------------------------------------------------------------------
# Chapter audio: generation stores through the storage service; reads of old rows
# ---------------------------------------------------------------------------


async def test_generated_chapter_audio_is_stored_under_a_real_key(
    db_session, org_a, storage, task_db, tenant_bypass, monkeypatch, tmp_path
):
    from app.models.audiobook import AudiobookChapter, AudiobookGenerationJob
    from app.tasks import audiobook_tasks

    ab, [chapter] = await _seed_project(db_session, org_a.org_id, [{"status": "pending"}])
    job = AudiobookGenerationJob(
        id=uuid.uuid4(), audiobook_project_id=ab.id, chapter_id=chapter.id, job_type="chapter_generate"
    )
    db_session.add(job)
    await db_session.commit()

    wav = tmp_path / "processed.wav"
    wav.write_bytes(_wav_bytes(0.2))

    class FakeTTS:
        async def generate_speech(self, text, voice_id, provider, params):
            return SimpleNamespace(audio_path=wav, cost_usd=0)

        async def close(self):
            return None

    processed = SimpleNamespace(
        audio_path=wav,
        duration_seconds=0.2,
        file_size_bytes=wav.stat().st_size,
        rms_db=-20,
        peak_db=-3,
        noise_floor_db=-70,
    )

    class FakeProcessor:
        def normalize(self, path):
            return processed

        apply_noise_gate = add_room_tone = normalize

        def convert_format(self, path, target_format):
            return processed

        def generate_waveform(self, path):
            return SimpleNamespace(peaks=[0.1], duration_seconds=0.2)

    monkeypatch.setattr(audiobook_tasks, "TTSEngine", FakeTTS)
    monkeypatch.setattr(audiobook_tasks, "AudioProcessor", FakeProcessor)

    # The task body opens its own event loop, so run it off this test's loop (as a worker would).
    result = await asyncio.to_thread(
        audiobook_tasks.generate_chapter_audio.apply,
        args=[str(job.id), str(chapter.id)],
        kwargs={"org_id": str(org_a.org_id)},
    )
    result.get()

    row = (
        await db_session.execute(
            select(AudiobookChapter).where(AudiobookChapter.id == chapter.id).execution_options(populate_existing=True)
        )
    ).scalar_one()
    key = f"audiobooks/{org_a.org_id}/{ab.id}/chapters/{chapter.id}.mp3"
    assert row.audio_url == key
    assert not row.audio_url.startswith("s3://")
    assert storage.objects[key] == (wav.read_bytes(), "audio/mpeg")


async def test_chapter_audio_link_is_presigned_and_legacy_rows_get_a_clear_409(
    client: AsyncClient, db_session: AsyncSession, org_a, org_b, storage, tenant_bypass
):
    from app.modules.audiobook import storage as ab_storage

    ab, [stored, legacy] = await _seed_project(
        db_session, org_a.org_id, [{"status": "review"}, {"status": "review", "audio_url": "s3:///tmp/x.mp3"}]
    )
    key = ab_storage.chapter_audio_key(org_a.org_id, ab.id, stored.id, "mp3")
    storage.objects[key] = (b"ID3", "audio/mpeg")
    stored.audio_url = key
    await db_session.commit()

    base = "/api/v1/audiobooks"
    ok = await client.get(f"{base}/{ab.id}/chapters/{stored.id}/audio", headers=org_a.headers)
    assert ok.status_code == 200, ok.text
    assert ok.json()["audio_url"].startswith(f"https://signed.example/{key}")

    old = await client.get(f"{base}/{ab.id}/chapters/{legacy.id}/audio", headers=org_a.headers)
    assert old.status_code == 409
    assert "Regenerate" in old.text

    other = await client.get(f"{base}/{ab.id}/chapters/{stored.id}/audio", headers=org_b.headers)
    assert other.status_code == 404


async def test_acx_validation_reads_chapter_audio_from_storage(
    client: AsyncClient, db_session: AsyncSession, org_a, storage, tenant_bypass, monkeypatch
):
    import importlib

    audio_processor = importlib.import_module("app.services.voiceforge.audio_processor")
    seen: list[bytes] = []

    def _fake_validate(self, path):
        seen.append(Path(path).read_bytes())
        return SimpleNamespace(overall_pass=True, checks=[])

    monkeypatch.setattr(audio_processor.AudioProcessor, "validate_acx", _fake_validate)
    ab, _ = await _seed_stored_project(db_session, storage, org_a.org_id, seconds=(0.1,))

    r = await client.post(f"{API}/{ab.id}/validate", headers=org_a.headers)
    assert r.status_code == 200, r.text
    assert r.json()["validated"] is True and r.json()["passed"] is True
    assert seen == [next(iter(storage.objects.values()))[0]]
