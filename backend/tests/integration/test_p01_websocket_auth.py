"""P-01 (T-047): WebSockets authenticate with the same checks as HTTP routes.

realtime/**, audiobook/websocket.py and dictation/websocket.py all go through
``core.dependencies.authenticate_websocket`` -> ``resolve_principal``: access
token type, live ``sid`` session, active user, org match (or an API key), and
the tenant context is set for the socket's lifetime. Writing, publishing and
audiobook rooms must belong to the caller's org.

On main: the realtime and audiobook sockets only checked a JWT signature
(refresh tokens, revoked sessions and deactivated users got in), book and
audiobook rooms were joinable across orgs, the dictation socket had no
authentication at all, and its stats write was refused by the tenant guard.
"""

from __future__ import annotations

import time
import uuid
from datetime import UTC, datetime, timedelta
from unittest.mock import patch

import pytest
import pytest_asyncio
from fastapi import status
from sqlalchemy import select
from sqlalchemy.exc import SQLAlchemyError
from starlette.websockets import WebSocketDisconnect, WebSocketState

from app.core.security import create_access_token, create_refresh_token, hash_password
from app.core.tenant import get_current_org
from app.database import get_db
from app.main import create_app
from app.models.audiobook import AudiobookProject
from app.models.dictation import DictationSession
from app.models.project import Book, Project, ProjectType
from app.models.user import User, UserSession
from app.modules.realtime import router as realtime
from app.modules.realtime.manager import ConnectionManager
from app.modules.realtime.schemas import WSChannel
from app.modules.users import api_keys

# ---------------------------------------------------------------------------
# Harness: the real app (for its get_db override) and a scripted socket
# ---------------------------------------------------------------------------


class FakeWebSocket:
    """Just enough of starlette's WebSocket for the handlers under test."""

    def __init__(self, app, incoming=()):
        self.app = app
        self.incoming = list(incoming)
        self.sent: list = []
        self.closed: tuple[int, str] | None = None
        self.accepted = False
        self.client_state = WebSocketState.CONNECTING

    async def accept(self, *a, **k):
        self.accepted = True
        self.client_state = WebSocketState.CONNECTED

    async def close(self, code=1000, reason=None):
        self.closed = (code, reason or "")
        self.client_state = WebSocketState.DISCONNECTED

    async def send_json(self, data, *a, **k):
        self.sent.append(data)

    async def send_text(self, data):
        self.sent.append(data)

    async def _next(self):
        if not self.incoming:
            raise WebSocketDisconnect(code=1000)
        return self.incoming.pop(0)

    async def receive_json(self, *a, **k):
        return await self._next()

    async def receive_text(self):
        return await self._next()

    async def receive(self):
        item = await self._next()
        return {"type": "websocket.receive", "text": item} if isinstance(item, str) else item


@pytest.fixture
def app(db_session):
    application = create_app()

    async def _override_get_db():
        try:
            yield db_session
            await db_session.commit()
        except SQLAlchemyError:
            await db_session.rollback()
            raise

    application.dependency_overrides[get_db] = _override_get_db
    yield application
    application.dependency_overrides.clear()


@pytest.fixture(autouse=True)
def local_manager():
    manager = ConnectionManager(redis_url=None)
    with patch.object(realtime, "manager", manager):
        yield manager


async def _token_for(db, user, *, revoked=False) -> str:
    login = UserSession(
        id=uuid.uuid4(),
        user_id=user.id,
        expires_at=datetime.now(UTC) + timedelta(days=7),
        revoked_at=datetime.now(UTC) if revoked else None,
    )
    db.add(login)
    await db.flush()
    return create_access_token({"sub": str(user.id), "org_id": str(user.org_id), "role": "owner", "sid": str(login.id)})


@pytest_asyncio.fixture
async def rooms(db_session, org_a, org_b, tenant_ctx):
    """A book and an audiobook project in each org."""
    out = {}
    for name, tenant in (("a", org_a), ("b", org_b)):
        with tenant_ctx(tenant.org_id):
            project = Project(org_id=tenant.org_id, title=f"P {name}", type=ProjectType.BOOK)
            db_session.add(project)
            await db_session.flush()
            book = Book(project_id=project.id, title=f"Book {name}")
            db_session.add(book)
            await db_session.flush()
            audiobook = AudiobookProject(org_id=tenant.org_id, book_id=book.id, title=f"AB {name}")
            db_session.add(audiobook)
            await db_session.flush()
        out[name] = {"book": str(book.id), "audiobook": str(audiobook.id)}
    await db_session.commit()
    return out


def _refused(ws: FakeWebSocket) -> bool:
    return ws.closed is not None and ws.closed[0] == status.WS_1008_POLICY_VIOLATION and not ws.accepted


# ---------------------------------------------------------------------------
# Same token checks as get_current_user
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_valid_access_token_connects(app, org_a):
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.AGENTS, str(org_a.org_id), org_a.token)
    assert ws.accepted
    assert ws.sent[0]["type"] == "connected"
    assert ws.sent[0]["user_id"] == str(org_a.user_id)


@pytest.mark.asyncio
async def test_refresh_token_is_rejected(app, db_session, org_a):
    login_sid = (
        await db_session.execute(select(UserSession.id).where(UserSession.user_id == org_a.user_id))
    ).scalar_one()
    refresh = create_refresh_token({"sub": str(org_a.user_id), "org_id": str(org_a.org_id), "sid": str(login_sid)})
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.AGENTS, str(org_a.org_id), refresh)
    assert _refused(ws)
    assert "access token" in ws.closed[1]


@pytest.mark.asyncio
async def test_revoked_session_is_rejected(app, db_session, org_a):
    token = await _token_for(db_session, org_a.user, revoked=True)
    await db_session.commit()
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.AGENTS, str(org_a.org_id), token)
    assert _refused(ws)
    assert "revoked" in ws.closed[1].lower()


@pytest.mark.asyncio
async def test_inactive_user_is_rejected(app, db_session, org_a):
    org_a.user.is_active = False
    await db_session.commit()
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.AGENTS, str(org_a.org_id), org_a.token)
    assert _refused(ws)
    assert "inactive" in ws.closed[1].lower()


@pytest.mark.asyncio
async def test_sessionless_token_is_rejected(app, org_a):
    token = create_access_token({"sub": str(org_a.user_id), "org_id": str(org_a.org_id), "role": "owner"})
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.AGENTS, str(org_a.org_id), token)
    assert _refused(ws)


@pytest.mark.asyncio
async def test_missing_token_is_rejected(app, org_a):
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.AGENTS, str(org_a.org_id), None)
    assert _refused(ws)


@pytest.mark.asyncio
async def test_api_key_authenticates_a_socket(app, db_session, org_a):
    minted = await api_keys.create_api_key(
        db_session, org_id=org_a.org_id, owner_user_id=org_a.user_id, name="ws", scopes=["read"]
    )
    await db_session.commit()
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.ANALYTICS, str(org_a.org_id), minted["key"])
    assert ws.accepted


@pytest.mark.asyncio
async def test_tenant_context_is_set_for_the_socket_lifetime(app, org_a, local_manager):
    seen = []
    original = local_manager.broadcast

    async def spy(channel, room_id, message):
        seen.append(get_current_org())
        await original(channel, room_id, message)

    ws = FakeWebSocket(app, incoming=[{"type": "metric_update"}, {"type": "metric_update"}])
    with patch.object(local_manager, "broadcast", spy):
        await realtime._ws_handler(ws, WSChannel.ANALYTICS, str(org_a.org_id), org_a.token)
    assert seen == [org_a.org_id, org_a.org_id]


@pytest.mark.asyncio
async def test_sender_cannot_spoof_user_id(app, org_a, local_manager):
    ws = FakeWebSocket(app, incoming=[{"type": "metric_update", "user_id": "someone-else"}])
    await realtime._ws_handler(ws, WSChannel.ANALYTICS, str(org_a.org_id), org_a.token)
    relayed = [m for m in ws.sent if m.get("type") == "metric_update"]
    assert relayed and relayed[0]["user_id"] == str(org_a.user_id)


# ---------------------------------------------------------------------------
# Room org checks: writing, publishing, audiobook
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel", "kind"),
    [(WSChannel.WRITING, "book"), (WSChannel.PUBLISHING, "book"), (WSChannel.AUDIOBOOK, "audiobook")],
)
async def test_cross_org_room_join_is_refused(app, org_a, rooms, channel, kind):
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, channel, rooms["b"][kind], org_a.token)
    assert _refused(ws)
    assert ws.closed[1] == "Room not found"


@pytest.mark.asyncio
@pytest.mark.parametrize(
    ("channel", "kind"),
    [(WSChannel.WRITING, "book"), (WSChannel.PUBLISHING, "book"), (WSChannel.AUDIOBOOK, "audiobook")],
)
async def test_own_org_room_join_is_admitted(app, org_a, rooms, channel, kind):
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, channel, rooms["a"][kind], org_a.token)
    assert ws.accepted
    assert ws.sent[0]["type"] == "connected"


@pytest.mark.asyncio
# Fixed id: xdist workers must collect identical parameter ids.
@pytest.mark.parametrize("room", ["book-1", "5b1e0f3a-9c4d-4e8b-a6f2-3d7c1b9e0a44"])
async def test_unknown_book_room_is_refused(app, org_a, room):
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.WRITING, room, org_a.token)
    assert _refused(ws)


@pytest.mark.asyncio
async def test_org_room_of_other_org_is_refused(app, org_a, org_b):
    ws = FakeWebSocket(app)
    await realtime._ws_handler(ws, WSChannel.AGENTS, str(org_b.org_id), org_a.token)
    assert _refused(ws)


# ---------------------------------------------------------------------------
# audiobook/websocket.py
# ---------------------------------------------------------------------------


@pytest.mark.asyncio
async def test_audiobook_socket_rejects_refresh_token(app, org_a, rooms):
    from app.modules.audiobook.websocket import audiobook_progress_ws

    refresh = create_refresh_token({"sub": str(org_a.user_id), "org_id": str(org_a.org_id), "sid": str(uuid.uuid4())})
    ws = FakeWebSocket(app)
    await audiobook_progress_ws(ws, rooms["a"]["audiobook"], token=refresh)
    assert _refused(ws)


@pytest.mark.asyncio
async def test_audiobook_socket_refuses_other_orgs_project(app, org_a, rooms):
    from app.modules.audiobook.websocket import audiobook_progress_ws

    ws = FakeWebSocket(app)
    await audiobook_progress_ws(ws, rooms["b"]["audiobook"], token=org_a.token)
    assert _refused(ws)
    assert ws.closed[1] == "Room not found"


# ---------------------------------------------------------------------------
# dictation/websocket.py: authenticated, own session only, stats saved
# ---------------------------------------------------------------------------


async def _dictation_session(db, tenant, tenant_ctx, user=None) -> uuid.UUID:
    with tenant_ctx(tenant.org_id):
        sess = DictationSession(org_id=tenant.org_id, user_id=(user or tenant.user).id, title="d")
        db.add(sess)
        await db.flush()
        sid = sess.id
    await db.commit()
    return sid


class _FakeASR:
    """Stands in for the speech engine: no audio, one final transcript at the end."""

    def __init__(self):
        self.started = []

    async def start_session(self, session_id, *a, **k):
        self.started.append(session_id)

        class _S:
            language = "en"

        return _S()

    async def end_session(self, session_id):
        return None

    async def process_audio_chunk(self, session_id, chunk):
        return None

    @staticmethod
    def detect_voice_commands(_text):
        return None

    async def close(self):
        pass


@pytest.mark.asyncio
async def test_dictation_socket_without_token_is_refused(app, db_session, org_a, tenant_ctx):
    from app.modules.dictation.websocket import dictation_ws

    sid = await _dictation_session(db_session, org_a, tenant_ctx)
    ws = FakeWebSocket(app)
    with patch("app.services.voiceforge.asr_engine.ASREngine", _FakeASR):
        await dictation_ws(ws, str(sid), token=None)
    assert _refused(ws)


@pytest.mark.asyncio
async def test_dictation_socket_refuses_other_orgs_session(app, db_session, org_a, org_b, tenant_ctx):
    from app.modules.dictation.websocket import dictation_ws

    sid_b = await _dictation_session(db_session, org_b, tenant_ctx)
    ws = FakeWebSocket(app)
    with patch("app.services.voiceforge.asr_engine.ASREngine", _FakeASR):
        await dictation_ws(ws, str(sid_b), token=org_a.token)
    assert _refused(ws)
    assert ws.closed[1] == "Session not found"


@pytest.mark.asyncio
async def test_dictation_socket_refuses_colleagues_session(app, db_session, org_a, tenant_ctx):
    from app.modules.dictation.websocket import dictation_ws

    colleague = User(
        id=uuid.uuid4(),
        org_id=org_a.org_id,
        email="colleague@example.com",
        password_hash=hash_password("x"),
        name="Colleague",
        role="writer",
        is_active=True,
    )
    db_session.add(colleague)
    await db_session.flush()
    sid = await _dictation_session(db_session, org_a, tenant_ctx, user=colleague)
    ws = FakeWebSocket(app)
    with patch("app.services.voiceforge.asr_engine.ASREngine", _FakeASR):
        await dictation_ws(ws, str(sid), token=org_a.token)
    assert _refused(ws)


@pytest.mark.asyncio
async def test_dictation_session_stats_are_saved(app, db_session, org_a, tenant_ctx):
    """End to end: connect, end the session, and the stats row is written.

    On main this write ran with no org context, the tenant guard refused it,
    and the handler only logged a warning.
    """
    from app.modules.dictation.websocket import dictation_ws

    org_id = org_a.org_id
    sid = await _dictation_session(db_session, org_a, tenant_ctx)
    ws = FakeWebSocket(app, incoming=['{"type": "ping"}', '{"type": "end_session"}'])
    with patch("app.services.voiceforge.asr_engine.ASREngine", _FakeASR):
        await dictation_ws(ws, str(sid), token=org_a.token)
    assert ws.accepted

    db_session.expire_all()
    with tenant_ctx(org_id):
        row = (await db_session.execute(select(DictationSession).where(DictationSession.id == sid))).scalar_one()
    assert row.status == "completed"
    assert row.words_dictated == 0


@pytest.mark.asyncio
async def test_dictation_stats_write_runs_under_tenant_context(app, db_session, org_a, tenant_ctx):
    """The write itself, called with no org context in the calling task."""
    from app.modules.dictation.websocket import _update_session_record

    org_id = org_a.org_id
    sid = await _dictation_session(db_session, org_a, tenant_ctx)
    assert get_current_org() is None
    principal = {"user_id": org_a.user_id, "org_id": org_id, "role": "owner", "session_id": None}
    await _update_session_record(FakeWebSocket(app), sid, principal, 42, time.time() - 90)

    db_session.expire_all()
    with tenant_ctx(org_id):
        row = (await db_session.execute(select(DictationSession).where(DictationSession.id == sid))).scalar_one()
    assert row.words_dictated == 42
    assert row.duration_seconds >= 89
    assert row.status == "completed"
