"""WebSocket endpoint for audiobook generation progress.

Subscribes to Redis pub/sub channel for a specific audiobook project
and relays generation progress events to the client in real time.

Events:
  - chapter_generation_started: {chapter_id, chapter_number}
  - chapter_generation_progress: {chapter_id, percent, stage}
  - chapter_generation_complete: {chapter_id, duration_seconds, audio_url}
  - chapter_generation_failed: {chapter_id, error}
  - mastering_progress: {percent, stage}
  - mastering_complete: {master_audio_url}
  - validation_complete: {passed, issues}
  - cost_update: {total_cost_usd, provider}
"""

from __future__ import annotations

import asyncio
import contextlib
import json
import logging

from fastapi import APIRouter, Query, WebSocket, WebSocketDisconnect

from app.config import get_settings
from app.core.dependencies import authenticate_websocket
from app.modules.realtime.router import authorize_ws_room
from app.modules.realtime.schemas import WSChannel

logger = logging.getLogger(__name__)

router = APIRouter()

# How long one wait for a client frame lasts before Redis is polled again.
_CLIENT_POLL_SECONDS = 0.1


def progress_channel(project_id: str) -> str:
    """The Redis pub/sub channel audiobook tasks publish a project's events on.

    One definition for both ends: ``app.tasks.audiobook_tasks._publish_event``
    publishes here and this socket subscribes here.
    """
    return f"audiobook:{project_id}:events"


@router.websocket("/ws/audiobook/{project_id}")
async def audiobook_progress_ws(
    websocket: WebSocket,
    project_id: str,
    token: str | None = Query(default=None),
) -> None:
    """Stream audiobook generation progress events via Redis pub/sub.

    Authenticated exactly like HTTP routes (``authenticate_websocket``), and
    the project must belong to the caller's organization.
    """
    principal = await authenticate_websocket(websocket, token)
    if principal is None:
        return
    if not await authorize_ws_room(websocket, WSChannel.AUDIOBOOK, project_id, principal["org_id"]):
        return

    await websocket.accept()
    logger.info("Audiobook WS connected: project=%s user=%s", project_id, principal["user_id"])

    # Subscribe to Redis pub/sub for this project
    import redis.asyncio as aioredis

    redis = aioredis.from_url(get_settings().REDIS_URL)
    channel_name = progress_channel(project_id)
    pubsub = redis.pubsub()
    await pubsub.subscribe(channel_name)

    try:
        while True:
            # Check for messages from Redis
            message = await pubsub.get_message(ignore_subscribe_messages=True, timeout=1.0)
            if message and message["type"] == "message":
                data = message["data"]
                if isinstance(data, bytes):
                    data = data.decode("utf-8")
                await websocket.send_text(data)

            # Check for client messages (ping) without blocking the relay.
            try:
                client_msg = await asyncio.wait_for(websocket.receive_text(), timeout=_CLIENT_POLL_SECONDS)
            except TimeoutError:
                continue
            with contextlib.suppress(ValueError, AttributeError):
                cmd = json.loads(client_msg)
                if cmd.get("type") == "ping":
                    await websocket.send_text(json.dumps({"type": "pong"}))
    except WebSocketDisconnect:
        logger.info("Audiobook WS disconnected: project=%s", project_id)
    except Exception as exc:
        logger.error("Audiobook WS error: %s", exc, exc_info=True)
    finally:
        await pubsub.unsubscribe(channel_name)
        await pubsub.close()
        await redis.close()
