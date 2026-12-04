"""WebSocket endpoints for the four real-time channels.

Each endpoint:
1. Authenticates the connection via a ``token`` query parameter (a JWT
   access token or an API key), with exactly the checks ``get_current_user``
   runs, and refuses rooms that belong to another organization.
2. Registers the WebSocket with the global ``ConnectionManager``.
3. Relays incoming client messages to the room via ``broadcast``.
4. Cleans up on disconnect.

The router is importable and can be registered on the FastAPI app via::

    from app.modules.realtime.router import router as realtime_router
    app.include_router(realtime_router)
"""

from __future__ import annotations

import logging
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import authenticate_websocket, connection_db
from app.models.audiobook import AudiobookProject
from app.models.project import Book, Project
from app.modules.realtime.manager import connection_manager
from app.modules.realtime.schemas import WSChannel

logger = logging.getLogger(__name__)

router = APIRouter()

# Module-level singleton.  ``startup`` / ``shutdown`` events wire it up
# with Redis when the application boots.
manager = connection_manager


# ---------------------------------------------------------------------------
# HTTP health-check so the "realtime" tag appears in the OpenAPI spec
# (WebSocket-only routes are excluded from the spec by default).
# ---------------------------------------------------------------------------


@router.get(
    "/api/v1/ws/status",
    summary="WebSocket subsystem status",
    description="Return status information for the WebSocket subsystem including active channels and rooms.",
)
async def ws_status() -> dict[str, Any]:
    """Return basic status information for the WebSocket subsystem."""
    return {
        "status": "ok",
        "channels": [ch.value for ch in WSChannel],
        "rooms": manager.get_all_rooms(),
    }


# ---------------------------------------------------------------------------
# Auth and room authorization
# ---------------------------------------------------------------------------

# Channels whose room id *is* an org id (see events.py: room_id = str(org_id)).
_ORG_ROOM_CHANNELS = frozenset({WSChannel.AGENTS, WSChannel.ANALYTICS})
# Channels whose room id is a book id (books.id; the org is the book's project's).
_BOOK_ROOM_CHANNELS = frozenset({WSChannel.WRITING, WSChannel.PUBLISHING})


async def _room_org_matches(db: AsyncSession, channel: WSChannel, room_id: str, org_id: UUID) -> bool:
    """Whether the room identified by ``(channel, room_id)`` belongs to ``org_id``.

    Unknown ids and other orgs' ids both answer False, so a refused join says
    nothing about whether the room exists.
    """
    if channel in _ORG_ROOM_CHANNELS:
        return room_id == str(org_id)

    try:
        room_uuid = UUID(room_id)
    except ValueError:
        return False

    if channel in _BOOK_ROOM_CHANNELS:
        stmt = (
            select(Book.id)
            .join(Project, Project.id == Book.project_id)
            .where(Book.id == room_uuid, Project.org_id == org_id, Book.deleted_at.is_(None))
        )
    elif channel == WSChannel.AUDIOBOOK:
        stmt = select(AudiobookProject.id).where(AudiobookProject.id == room_uuid, AudiobookProject.org_id == org_id)
    else:  # a channel added without a rule is refused, not opened
        return False
    return (await db.execute(stmt)).first() is not None


async def authorize_ws_room(websocket: WebSocket, channel: WSChannel, room_id: str, org_id: UUID) -> bool:
    """Check the caller's org owns the room; close with 1008 and return False if not."""
    if channel in _ORG_ROOM_CHANNELS:
        allowed = room_id == str(org_id)
    else:
        async with connection_db(websocket) as db:
            allowed = await _room_org_matches(db, channel, room_id, org_id)
    if not allowed:
        await websocket.close(code=status.WS_1008_POLICY_VIOLATION, reason="Room not found")
    return allowed


# ---------------------------------------------------------------------------
# Generic handler
# ---------------------------------------------------------------------------


async def _ws_handler(
    websocket: WebSocket,
    channel: WSChannel,
    room_id: str,
    token: str | None,
) -> None:
    """Shared logic for all WebSocket endpoints.

    Authentication is ``authenticate_websocket``: the same checks as every
    HTTP route (access token type, live ``sid`` session, active user, org
    match; or an API key), and it scopes the tenant guard to the caller's org
    for the socket's lifetime. Then the room must belong to that org.
    """
    principal = await authenticate_websocket(websocket, token)
    if principal is None:
        return
    user_id = str(principal["user_id"])

    if not await authorize_ws_room(websocket, channel, room_id, principal["org_id"]):
        return

    # Connect
    await manager.connect(websocket, channel, room_id)

    # Send a welcome message with connection metadata
    await manager.send_personal(
        websocket,
        {
            "type": "connected",
            "channel": channel.value,
            "room_id": room_id,
            "user_id": user_id,
        },
    )

    try:
        while True:
            data = await websocket.receive_json()
            if not isinstance(data, dict):
                continue
            # Client messages are broadcast to the room. The sender is who
            # authenticated, not whatever the client claims.
            data["user_id"] = user_id
            await manager.broadcast(channel, room_id, data)
    except WebSocketDisconnect:
        await manager.disconnect(websocket, channel, room_id)
    except ConnectionError as exc:
        logger.error(
            "Connection lost on WebSocket: channel=%s room=%s — %s",
            channel.value,
            room_id,
            exc,
        )
        await manager.disconnect(websocket, channel, room_id)
    except RuntimeError as exc:
        logger.error(
            "Runtime error on WebSocket: channel=%s room=%s — %s",
            channel.value,
            room_id,
            exc,
        )
        await manager.disconnect(websocket, channel, room_id)


# ---------------------------------------------------------------------------
# Endpoints
# ---------------------------------------------------------------------------


@router.websocket("/api/v1/ws/writing/{book_id}")
async def ws_writing(
    websocket: WebSocket,
    book_id: str,
    token: str | None = Query(default=None),
) -> None:
    """Live writing collaboration: cursor_move, text_change, ai_suggestion, save_ack."""
    await _ws_handler(websocket, WSChannel.WRITING, book_id, token)


@router.websocket("/api/v1/ws/agents/{org_id}")
async def ws_agents(
    websocket: WebSocket,
    org_id: str,
    token: str | None = Query(default=None),
) -> None:
    """Agent status updates: task_started, task_progress, task_completed, task_failed, budget_alert."""
    await _ws_handler(websocket, WSChannel.AGENTS, org_id, token)


@router.websocket("/api/v1/ws/analytics/{org_id}")
async def ws_analytics(
    websocket: WebSocket,
    org_id: str,
    token: str | None = Query(default=None),
) -> None:
    """Analytics dashboard updates: metric_update, alert_triggered, report_ready."""
    await _ws_handler(websocket, WSChannel.ANALYTICS, org_id, token)


@router.websocket("/api/v1/ws/publishing/{book_id}")
async def ws_publishing(
    websocket: WebSocket,
    book_id: str,
    token: str | None = Query(default=None),
) -> None:
    """Publishing pipeline status: validation_progress, upload_progress, listing_synced."""
    await _ws_handler(websocket, WSChannel.PUBLISHING, book_id, token)


@router.websocket("/api/v1/ws/audiobook/{project_id}")
async def ws_audiobook(
    websocket: WebSocket,
    project_id: str,
    token: str | None = Query(default=None),
) -> None:
    """Audiobook generation progress.

    Events: chapter_generation_started/progress/complete/failed,
    mastering_progress/complete, validation_complete, cost_update.
    """
    await _ws_handler(websocket, WSChannel.AUDIOBOOK, project_id, token)
