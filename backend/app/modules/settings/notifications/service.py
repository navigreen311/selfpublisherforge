"""Settings service: notifications (owner during the platform sprint: P-08).

Decision D-8: preferences are read from and written to the
``notification_preferences`` table -- the same rows delivery reads
(``app/modules/notifications/delivery.py``). One row per
``(user, channel, event type)``, plus a per-user settings row carrying the
quiet hours and timezone.

``users.preferences["notifications"]`` (and its ``quiet_hours_*`` siblings)
is DEPRECATED: this module used to read and write it, while delivery never
looked at it, so opt-outs made here changed nothing. Migration 037 copied the
JSON into the table; nothing reads or writes the JSON key any more. It is left
in place because the User model belongs to another package.
"""

from __future__ import annotations

from datetime import UTC, datetime, time
from typing import Any
from uuid import UUID

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.user import User
from app.modules.notifications.delivery import (
    CONFIGURABLE_EVENT_TYPES,
    SETTINGS_CHANNELS,
    URGENT_EVENT_TYPES,
    USER_SETTINGS_CATEGORY,
    default_timezone_name,
    load_preference_rows,
)
from app.modules.notifications.models import NotificationChannel, NotificationPreference


async def _require_user(db: AsyncSession, user_id: UUID) -> None:
    exists = (await db.execute(select(User.id).where(User.id == user_id))).scalar_one_or_none()
    if exists is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="User not found")


def _fmt(value: time | None) -> str | None:
    return value.strftime("%H:%M") if value is not None else None


def _parse(value: str | None) -> time | None:
    if value is None or value == "":
        return None
    return time.fromisoformat(value)


def _render(rows: list[NotificationPreference]) -> dict[str, Any]:
    choices: dict[tuple[str, str], bool] = {}
    settings_row: NotificationPreference | None = None
    for row in rows:
        if row.category == USER_SETTINGS_CATEGORY:
            settings_row = row
            continue
        choices[(NotificationChannel(row.channel).value, row.category)] = bool(row.enabled)

    # Every configurable event, with its effective value on every settings
    # channel: a missing row is "enabled" -- exactly what delivery assumes.
    preferences = {
        event: {channel.value: choices.get((channel.value, event), True) for channel in SETTINGS_CHANNELS}
        for event in CONFIGURABLE_EVENT_TYPES
    }
    return {
        "preferences": preferences,
        "quiet_hours_start": _fmt(settings_row.quiet_hours_start) if settings_row else None,
        "quiet_hours_end": _fmt(settings_row.quiet_hours_end) if settings_row else None,
        "timezone": (settings_row.timezone if settings_row and settings_row.timezone else default_timezone_name()),
        "urgent_event_types": sorted(URGENT_EVENT_TYPES),
    }


async def get_notification_prefs(db: AsyncSession, user_id: UUID) -> dict:
    """The user's notification settings, from the notification_preferences table."""
    await _require_user(db, user_id)
    return _render(await load_preference_rows(db, user_id))


async def update_notification_prefs(db: AsyncSession, user_id: UUID, data: dict) -> dict:
    """Apply a partial update (see NotificationSettingsUpdate) and return the result.

    ``data`` is the request body dumped with ``exclude_unset=True``, so a key
    that is present means "change this", including to ``None``.
    """
    await _require_user(db, user_id)
    rows = await load_preference_rows(db, user_id)
    by_key = {(NotificationChannel(r.channel).value, r.category): r for r in rows}
    now = datetime.now(UTC)

    for event, channels in (data.get("preferences") or {}).items():
        for channel_key, enabled in channels.items():
            existing = by_key.get((channel_key, event))
            if existing is not None:
                if existing.enabled != enabled:
                    existing.enabled = enabled
                    existing.updated_at = now
            else:
                row = NotificationPreference(
                    user_id=user_id,
                    channel=NotificationChannel(channel_key),
                    category=event,
                    enabled=enabled,
                    preferences={},
                    updated_at=now,
                )
                db.add(row)
                by_key[(channel_key, event)] = row

    touches_settings = any(k in data for k in ("quiet_hours_start", "quiet_hours_end", "timezone"))
    if touches_settings:
        settings_row = next((r for r in rows if r.category == USER_SETTINGS_CATEGORY), None)
        start = settings_row.quiet_hours_start if settings_row else None
        end = settings_row.quiet_hours_end if settings_row else None
        tz = settings_row.timezone if settings_row else None
        if "quiet_hours_start" in data:
            start = _parse(data["quiet_hours_start"])
        if "quiet_hours_end" in data:
            end = _parse(data["quiet_hours_end"])
        if "timezone" in data:
            tz = data["timezone"] or None

        if (start is None) != (end is None):
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="quiet_hours_start and quiet_hours_end must both be set or both be cleared",
            )
        if start is not None and start == end:
            raise HTTPException(
                status_code=status.HTTP_422_UNPROCESSABLE_ENTITY,
                detail="quiet hours must not start and end at the same time",
            )

        if settings_row is None:
            settings_row = NotificationPreference(
                user_id=user_id,
                channel=NotificationChannel.IN_APP,
                category=USER_SETTINGS_CATEGORY,
                enabled=True,
                preferences={},
            )
            db.add(settings_row)
        settings_row.quiet_hours_start = start
        settings_row.quiet_hours_end = end
        settings_row.timezone = tz
        settings_row.updated_at = now

    await db.commit()
    return await get_notification_prefs(db, user_id)
