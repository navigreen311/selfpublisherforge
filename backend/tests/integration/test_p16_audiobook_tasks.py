"""P-16: audiobook Celery tasks look ids up inside the caller's org only.

Tasks run inside the logged Celery bypass, so before P-16 a job or chapter id
from any organization was loaded and processed. Now the services pass
``org_id``, the task narrows itself with ``tenant_context(org_id)`` and every
by-id lookup joins to the project's org. A task with no org refuses.
"""

from __future__ import annotations

import uuid

import pytest
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession, async_sessionmaker

from app.tasks import audiobook_tasks

pytestmark = [pytest.mark.asyncio, pytest.mark.usefixtures("tenant_bypass")]


async def _seed(db: AsyncSession, org_id: uuid.UUID):
    from app.models.audiobook import AudiobookChapter, AudiobookGenerationJob, AudiobookProject
    from app.models.project import Book, Project, ProjectType

    project = Project(id=uuid.uuid4(), org_id=org_id, title="P", type=ProjectType.BOOK)
    db.add(project)
    await db.flush()
    book = Book(id=uuid.uuid4(), project_id=project.id, title="B")
    db.add(book)
    await db.flush()
    ab = AudiobookProject(id=uuid.uuid4(), org_id=org_id, book_id=book.id, title="AB")
    db.add(ab)
    await db.flush()
    chapter = AudiobookChapter(
        id=uuid.uuid4(), audiobook_project_id=ab.id, chapter_number=1, source_text="Hi.", status="pending"
    )
    db.add(chapter)
    await db.flush()
    job = AudiobookGenerationJob(
        id=uuid.uuid4(),
        audiobook_project_id=ab.id,
        chapter_id=chapter.id,
        job_type="chapter_generate",
        status="queued",
    )
    db.add(job)
    await db.commit()
    return ab.id, chapter.id, job.id


@pytest.fixture
def task_sessions(db_session, monkeypatch):
    """Point the task module's session factory at the test database."""
    factory = async_sessionmaker(db_session.bind, class_=AsyncSession, expire_on_commit=False)
    monkeypatch.setattr(audiobook_tasks, "async_session", factory)
    monkeypatch.setattr(audiobook_tasks, "_publish_event", lambda *a, **k: None)
    return factory


@pytest.fixture
def org_ids():
    return uuid.uuid4(), uuid.uuid4()


async def test_load_chapter_job_is_org_scoped(db_session, task_sessions, org_ids):
    org_a, org_b = org_ids
    _project_id, chapter_id, job_id = await _seed(db_session, org_a)

    async with task_sessions() as db:
        assert await audiobook_tasks._load_chapter_job(db, str(job_id), str(chapter_id), str(org_b)) is None
        loaded = await audiobook_tasks._load_chapter_job(db, str(job_id), str(chapter_id), str(org_a))
    assert loaded is not None
    job, chapter, _project = loaded
    assert (job.id, chapter.id) == (job_id, chapter_id)


async def test_generate_chapter_for_another_org_does_nothing(db_session, task_sessions, org_ids, monkeypatch):
    from app.models.audiobook import AudiobookChapter, AudiobookGenerationJob

    org_a, org_b = org_ids
    _project_id, chapter_id, job_id = await _seed(db_session, org_a)

    def _tts_must_not_run(*_a, **_k):
        raise AssertionError("TTS ran for a job outside the task's org")

    monkeypatch.setattr(audiobook_tasks, "TTSEngine", _tts_must_not_run)

    await audiobook_tasks._generate_chapter_async(None, str(job_id), str(chapter_id), str(org_b))

    async with task_sessions() as db:
        job = (await db.execute(select(AudiobookGenerationJob).where(AudiobookGenerationJob.id == job_id))).scalar_one()
        chapter = (await db.execute(select(AudiobookChapter).where(AudiobookChapter.id == chapter_id))).scalar_one()
    assert job.status == "queued"
    assert chapter.status == "pending"


async def test_generate_chapter_without_org_refuses(monkeypatch):
    def _must_not_run(_coro):
        _coro.close()
        raise AssertionError("task ran without an org")

    from app.tasks.reliability import MissingOrgIdError

    monkeypatch.setattr(audiobook_tasks, "_run_async", _must_not_run)
    # P-23: the OrgScopedTask base refuses before the body runs (a permanent
    # error, dead-lettered by a worker) instead of the body returning None.
    with pytest.raises(MissingOrgIdError):
        audiobook_tasks.generate_chapter_audio(str(uuid.uuid4()), str(uuid.uuid4()))
    with pytest.raises(MissingOrgIdError):
        audiobook_tasks.generate_all_chapters(str(uuid.uuid4()))


async def test_generate_all_is_org_scoped(db_session, task_sessions, org_ids, monkeypatch):
    from app.models.audiobook import AudiobookGenerationJob

    org_a, org_b = org_ids
    project_id, chapter_id, _job_id = await _seed(db_session, org_a)

    calls: list[tuple[tuple, dict]] = []
    monkeypatch.setattr(audiobook_tasks.generate_chapter_audio, "delay", lambda *a, **k: calls.append((a, k)))

    await audiobook_tasks._generate_all_async(str(project_id), False, str(org_b))
    assert calls == []

    await audiobook_tasks._generate_all_async(str(project_id), False, str(org_a))
    assert len(calls) == 1
    args, kwargs = calls[0]
    assert args[1] == str(chapter_id)
    assert kwargs == {"org_id": str(org_a)}

    async with task_sessions() as db:
        jobs = (
            (
                await db.execute(
                    select(AudiobookGenerationJob).where(AudiobookGenerationJob.audiobook_project_id == project_id)
                )
            )
            .scalars()
            .all()
        )
    assert len(jobs) == 2  # the seeded one + the one org A's run created
