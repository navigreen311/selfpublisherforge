"""Q-04: privacy erasure deletes the user's dictation recordings from storage.

Fails on main: erasure there only clears ``audio_recording_url`` (the P-12
registry's ``anonymise`` entry) and never calls the store, so the recording
stays in the bucket with nothing pointing at it.

Storage is the P-12 export-store double (``storage.get_export_store``), the
same object production erasure deletes export bundles through.
"""

from __future__ import annotations

import uuid
from datetime import UTC, datetime, timedelta

import pytest
from sqlalchemy import select

from app.config import get_settings
from app.core.tenant import tenant_bypass
from app.models.dictation import DictationSession
from app.models.platform import PlatformAuditLog
from app.models.user import User
from app.modules.privacy import service, storage
from app.modules.privacy.models import KIND_ERASURE, STATUS_COMPLETED, STATUS_SCHEDULED, PrivacyRequest

BUCKET = get_settings().S3_BUCKET


class MemoryStore:
    def __init__(self):
        self.objects: dict[str, bytes] = {}
        self.deleted: list[str] = []

    def put(self, key, data):
        self.objects[key] = data

    def get(self, key):
        return self.objects[key]

    def delete(self, key):
        self.deleted.append(key)
        self.objects.pop(key, None)


@pytest.fixture
def store(monkeypatch):
    s = MemoryStore()
    monkeypatch.setattr(storage, "get_export_store", lambda: s)
    return s


async def _user(db, org_id) -> uuid.UUID:
    user = User(
        id=uuid.uuid4(),
        org_id=org_id,
        email=f"{uuid.uuid4().hex[:10]}@example.com",
        password_hash="x",
        name="Voice Owner",
        role="writer",
        is_active=True,
    )
    db.add(user)
    await db.flush()
    return user.id


async def _session(db, org_id, user_id, url) -> uuid.UUID:
    s = DictationSession(
        id=uuid.uuid4(), org_id=org_id, user_id=user_id, raw_transcript="chapter words", audio_recording_url=url
    )
    db.add(s)
    await db.flush()
    return s.id


async def _due_erasure(db, org_id, user_id) -> uuid.UUID:
    req = PrivacyRequest(
        id=uuid.uuid4(),
        org_id=org_id,
        user_id=user_id,
        kind=KIND_ERASURE,
        status=STATUS_SCHEDULED,
        scheduled_for=datetime.now(UTC) - timedelta(minutes=1),
    )
    db.add(req)
    await db.flush()
    return req.id


async def _seed(db, org_a, org_b, store):
    """Me (3 recordings, one outside our bucket), a colleague, a stranger in org B."""
    with tenant_bypass("pytest: seed dictation sessions in two orgs"):
        me = await _user(db, org_a.org_id)
        colleague = await _user(db, org_a.org_id)
        stranger = await _user(db, org_b.org_id)
        mine = {
            f"dictation/{org_a.org_id}/a.wav": f"dictation/{org_a.org_id}/a.wav",
            f"s3://{BUCKET}/dictation/{org_a.org_id}/b.wav": f"dictation/{org_a.org_id}/b.wav",
            f"https://{BUCKET}.s3.us-east-1.amazonaws.com/dictation/{org_a.org_id}/c.wav": (
                f"dictation/{org_a.org_id}/c.wav"
            ),
        }
        my_sessions = [await _session(db, org_a.org_id, me, url) for url in mine]
        my_sessions.append(await _session(db, org_a.org_id, me, "https://elsewhere.example.com/rec.wav"))
        await _session(db, org_a.org_id, me, None)  # a session with no recording
        col_key = f"dictation/{org_a.org_id}/colleague.wav"
        col_session = await _session(db, org_a.org_id, colleague, col_key)
        str_key = f"dictation/{org_b.org_id}/stranger.wav"
        await _session(db, org_b.org_id, stranger, str_key)
        rid = await _due_erasure(db, org_a.org_id, me)
        await db.commit()
    for key in [*mine.values(), col_key, str_key]:
        store.put(key, b"RIFF....WAVE")
    return me, rid, set(mine.values()), my_sessions, col_key, col_session, str_key


async def _req(db, rid) -> PrivacyRequest:
    with tenant_bypass("pytest: read a privacy request"):
        db.expire_all()
        return (await db.execute(select(PrivacyRequest).where(PrivacyRequest.id == rid))).scalar_one()


@pytest.mark.asyncio
async def test_erasure_deletes_my_recordings_and_only_mine(db_session, org_a, org_b, store):
    me, rid, my_keys, my_sessions, col_key, col_session, str_key = await _seed(db_session, org_a, org_b, store)

    outcome = await service.execute_erasure(db_session, rid)
    await db_session.commit()
    assert outcome == STATUS_COMPLETED

    # My three managed recordings are gone from the bucket.
    assert my_keys.isdisjoint(store.objects)
    assert set(store.deleted) == my_keys
    # The colleague's (same org) and the stranger's (other org) are untouched.
    assert col_key in store.objects and str_key in store.objects

    with tenant_bypass("pytest: read dictation sessions"):
        db_session.expire_all()
        rows = {
            s.id: s
            for s in (await db_session.execute(select(DictationSession).where(DictationSession.user_id == me)))
            .scalars()
            .all()
        }
        colleague = (
            await db_session.execute(select(DictationSession).where(DictationSession.id == col_session))
        ).scalar_one()
    # Links cleared (registry), transcripts kept (org content).
    assert all(rows[sid].audio_recording_url is None for sid in my_sessions)
    assert all(r.raw_transcript == "chapter words" for r in rows.values())
    assert colleague.audio_recording_url == col_key

    audit = (
        await db_session.execute(
            select(PlatformAuditLog).where(
                PlatformAuditLog.action == "privacy.erasure_completed", PlatformAuditLog.target_id == str(rid)
            )
        )
    ).scalar_one()
    assert audit.metadata_["rows"]["dictation_audio_deleted"] == 3
    # The foreign link cannot be deleted by us, and the record says so.
    assert audit.metadata_["rows"]["dictation_audio_unmanaged"] == 1


@pytest.mark.asyncio
async def test_storage_failure_leaves_the_erasure_scheduled_for_retry(db_session, org_a, org_b, monkeypatch):
    class Broken(MemoryStore):
        def delete(self, key):
            raise OSError("s3 unreachable")

    broken = Broken()
    monkeypatch.setattr(storage, "get_export_store", lambda: broken)
    me, rid, my_keys, my_sessions, *_ = await _seed(db_session, org_a, org_b, broken)

    with pytest.raises(service.ErasureStorageError) as info:
        await service.execute_erasure(db_session, rid)
    await db_session.rollback()

    # Transient, so the erase task retries it (and the sweep finds it again).
    from app.tasks.reliability import is_transient

    assert is_transient(info.value)
    req = await _req(db_session, rid)
    assert req.status == STATUS_SCHEDULED
    with tenant_bypass("pytest: read dictation sessions"):
        user = (await db_session.execute(select(User).where(User.id == me))).scalar_one()
        links = (
            (
                await db_session.execute(
                    select(DictationSession.audio_recording_url).where(DictationSession.user_id == me)
                )
            )
            .scalars()
            .all()
        )
    # Nothing was erased: the account and the links are intact for the retry.
    assert user.deleted_at is None
    assert sum(1 for link in links if link) == 4

    # Storage back: the retry completes.
    good = MemoryStore()
    monkeypatch.setattr(storage, "get_export_store", lambda: good)
    assert await service.execute_erasure(db_session, rid) == STATUS_COMPLETED
    assert set(good.deleted) == my_keys


@pytest.mark.parametrize(
    "url, expected",
    [
        ("dictation/o/s.wav", "dictation/o/s.wav"),
        ("/dictation/o/s.wav", "dictation/o/s.wav"),
        (f"s3://{BUCKET}/dictation/o/s.wav", "dictation/o/s.wav"),
        ("s3://someone-elses-bucket/dictation/o/s.wav", None),
        (f"https://{BUCKET}.s3.amazonaws.com/dictation/o/s%20x.wav", "dictation/o/s x.wav"),
        (f"https://{BUCKET}.s3.eu-west-1.amazonaws.com/dictation/o/s.wav", "dictation/o/s.wav"),
        (f"https://s3.eu-west-1.amazonaws.com/{BUCKET}/dictation/o/s.wav", "dictation/o/s.wav"),
        ("https://s3.amazonaws.com/other-bucket/dictation/o/s.wav", None),
        ("https://cdn.example.com/dictation/o/s.wav", None),
        ("", None),
        (None, None),
    ],
)
def test_dictation_audio_key(url, expected):
    assert storage.dictation_audio_key(url) == expected
