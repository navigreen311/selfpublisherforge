"""Notification preferences in one store (P-08, decision D-8); quiet hours.

Slot 11 of the platform sprint, assigned to P-08.

Upgrade:
1. ``notification_preferences``: drop ``UNIQUE(user_id)`` (from migration 018,
   one row per user), which made per-channel/per-event rows impossible.
2. ``notification_preferences.timezone`` (IANA zone of the quiet hours).
3. ``notifications.event_type`` and ``notifications.deferred_until``
   (quiet-hours deferral).
4. Copy every user's ``users.preferences["notifications"]`` (both shapes ever
   written: event-keyed ``{event: {channel: bool}}`` as the settings page
   sent it, and channel-keyed ``{channel: {event: bool}}`` as the old default)
   and ``quiet_hours_start``/``quiet_hours_end`` into the table. Rows already
   in the table win (``ON CONFLICT DO NOTHING``). The JSON key is left in
   place (deprecated, no longer read or written).

Downgrade reverses it: the table's choices are written back into
``users.preferences`` (so the pre-037 settings code sees the current state),
rows beyond one per user are removed so ``UNIQUE(user_id)`` can return, and
the columns are dropped.

Revision ID: 037_slot_11
Revises: 036_slot_10
Create Date: 2026-12-03
"""

from __future__ import annotations

import json
import re
from datetime import time
from typing import Any

import sqlalchemy as sa
from alembic import op

revision = "037_slot_11"
down_revision = "036_slot_10"
branch_labels = None
depends_on = None

CHANNELS = ("email", "in_app", "push")
SETTINGS_CATEGORY = "_settings"
_HHMM = re.compile(r"^([01]\d|2[0-3]):([0-5]\d)(:[0-5]\d)?$")


def _as_dict(value: Any) -> dict:
    if isinstance(value, str):
        try:
            value = json.loads(value)
        except ValueError:
            return {}
    return value if isinstance(value, dict) else {}


def _parse_time(value: Any) -> time | None:
    if not isinstance(value, str):
        return None
    m = _HHMM.match(value.strip())
    if not m:
        return None
    return time(int(m.group(1)), int(m.group(2)))


def _valid_category(value: Any) -> bool:
    return isinstance(value, str) and 0 < len(value) <= 100 and value != SETTINGS_CATEGORY


def extract_choices(notifications: Any) -> list[tuple[str, str, bool]]:
    """(channel, event, enabled) triples from either JSON shape."""
    out: list[tuple[str, str, bool]] = []
    for key, inner in _as_dict(notifications).items():
        if not isinstance(inner, dict):
            continue
        if key in CHANNELS:  # channel-keyed: {"email": {"book_published": true}}
            out.extend((key, ev, en) for ev, en in inner.items() if isinstance(en, bool) and _valid_category(ev))
        elif _valid_category(key):  # event-keyed: {"book_published": {"email": true}}
            out.extend((ch, key, en) for ch, en in inner.items() if ch in CHANNELS and isinstance(en, bool))
    return out


def upgrade() -> None:
    op.execute("ALTER TABLE notification_preferences DROP CONSTRAINT IF EXISTS notification_preferences_user_id_key")
    op.add_column("notification_preferences", sa.Column("timezone", sa.String(length=64), nullable=True))
    op.add_column("notifications", sa.Column("event_type", sa.String(length=100), nullable=True))
    op.add_column("notifications", sa.Column("deferred_until", sa.DateTime(timezone=True), nullable=True))

    bind = op.get_bind()
    users = bind.execute(
        sa.text("SELECT id, preferences::text AS preferences FROM users WHERE preferences IS NOT NULL")
    )
    insert_choice = sa.text(
        "INSERT INTO notification_preferences (user_id, channel, category, enabled, preferences, updated_at) "
        "VALUES (:user_id, CAST(:channel AS notification_channel_enum), :category, :enabled, '{}'::jsonb, now()) "
        "ON CONFLICT (user_id, channel, category) DO NOTHING"
    )
    insert_settings = sa.text(
        "INSERT INTO notification_preferences "
        "(user_id, channel, category, enabled, preferences, quiet_hours_start, quiet_hours_end, updated_at) "
        "VALUES (:user_id, 'in_app', :category, true, '{}'::jsonb, :start, :end, now()) "
        "ON CONFLICT (user_id, channel, category) DO NOTHING"
    )
    for user_id, raw in users.fetchall():
        prefs = _as_dict(raw)
        for channel, event, enabled in extract_choices(prefs.get("notifications")):
            bind.execute(insert_choice, {"user_id": user_id, "channel": channel, "category": event, "enabled": enabled})
        start = _parse_time(prefs.get("quiet_hours_start"))
        end = _parse_time(prefs.get("quiet_hours_end"))
        if start is not None and end is not None and start != end:
            bind.execute(
                insert_settings, {"user_id": user_id, "category": SETTINGS_CATEGORY, "start": start, "end": end}
            )


def downgrade() -> None:
    bind = op.get_bind()
    rows = bind.execute(
        sa.text(
            "SELECT user_id, channel::text, category, enabled, quiet_hours_start, quiet_hours_end "
            "FROM notification_preferences"
        )
    ).fetchall()
    per_user: dict[Any, dict[str, Any]] = {}
    for user_id, channel, category, enabled, start, end in rows:
        entry = per_user.setdefault(user_id, {})
        if category == SETTINGS_CATEGORY:
            entry["quiet_hours_start"] = start.strftime("%H:%M") if start else None
            entry["quiet_hours_end"] = end.strftime("%H:%M") if end else None
        elif category is not None and channel is not None:
            entry.setdefault("notifications", {}).setdefault(category, {})[channel] = bool(enabled)
    write_back = sa.text(
        "UPDATE users SET preferences = COALESCE(preferences, '{}'::jsonb) || CAST(:patch AS jsonb) WHERE id = :id"
    )
    for user_id, patch in per_user.items():
        bind.execute(write_back, {"id": user_id, "patch": json.dumps(patch)})

    op.execute(
        "DELETE FROM notification_preferences WHERE id NOT IN ("
        "SELECT DISTINCT ON (user_id) id FROM notification_preferences "
        "ORDER BY user_id, (category = '_settings'), id)"
    )
    op.drop_column("notifications", "deferred_until")
    op.drop_column("notifications", "event_type")
    op.drop_column("notification_preferences", "timezone")
    op.create_unique_constraint("notification_preferences_user_id_key", "notification_preferences", ["user_id"])
