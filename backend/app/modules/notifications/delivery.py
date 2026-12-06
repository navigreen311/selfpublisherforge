"""Delivery policy for notifications: event catalogue, opt-outs, quiet hours.

Decision D-8: the ``notification_preferences`` table is the only store for a
user's notification preferences. Settings writes it, delivery reads it. The
``users.preferences["notifications"]`` JSON key that settings used to write is
deprecated: nothing reads or writes it any more (migration 037 copied it into
the table).

How the table is used
---------------------

* One row per ``(user_id, channel, category)``: ``category`` is an *event
  type* (``book_published``, ``security_alert``, ...), ``enabled`` is the
  user's choice for that channel. No row means enabled (opt-out model).
* One extra row per user with ``category = USER_SETTINGS_CATEGORY`` holds the
  user-level settings that are not per event: ``quiet_hours_start``,
  ``quiet_hours_end`` and ``timezone``. Its ``channel``/``enabled`` carry no
  meaning.

Channels
--------

* ``in_app`` -- the inbox row (``notifications`` table) and its live
  WebSocket push.
* ``email`` -- the templated email.
* ``push`` -- stored for clients that set it; there is no push provider, so
  nothing is delivered on it.

Quiet hours
-----------

A user may set a daily window (local wall-clock times in their timezone,
default ``settings.QUIET_HOURS_DEFAULT_TZ``; the window may cross midnight).
During it a *non-urgent* notification is deferred: its inbox row is written
(silently) but its live push and its email wait until the window ends. Urgent
event types (``URGENT_EVENT_TYPES``) are delivered at once.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass, field
from datetime import UTC, datetime, time, timedelta
from uuid import UUID
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.modules.notifications.models import (
    NotificationChannel,
    NotificationPreference,
    NotificationType,
)

logger = logging.getLogger(__name__)

# The reserved category of the per-user settings row (quiet hours, timezone).
USER_SETTINGS_CATEGORY = "_settings"

# Event types a user can configure on the settings page, in display order.
# The frontend shows exactly these (it reads them from the GET response).
CONFIGURABLE_EVENT_TYPES: tuple[str, ...] = (
    "book_published",
    "export_completed",
    "ai_task_completed",
    "new_review",
    "bsr_change",
    "price_change",
    "arc_review_posted",
    "team_member_joined",
    "weekly_digest",
    "monthly_analytics",
    "budget_warning",
    "security_alert",
)

# Urgent event types are delivered even during quiet hours.
URGENT_EVENT_TYPES: frozenset[str] = frozenset({"security_alert"})

# Channels the settings page edits per event.
SETTINGS_CHANNELS: tuple[NotificationChannel, ...] = (
    NotificationChannel.EMAIL,
    NotificationChannel.IN_APP,
)

# A notification created without an explicit event type takes one from its
# NotificationType. Types with no entry use their own value as the category
# (``info``, ``warning``, ...), which a user can still opt out of through
# ``PATCH /notifications/preferences``.
_TYPE_TO_EVENT: dict[NotificationType, str] = {
    NotificationType.AI_COMPLETE: "ai_task_completed",
    NotificationType.PUBLISH_STATUS: "book_published",
    NotificationType.TEAM_INVITE: "team_invite",
}


def resolve_event_type(notification_type: NotificationType, event_type: str | None) -> str:
    """The preference category a notification is checked against."""
    if event_type:
        return event_type
    return _TYPE_TO_EVENT.get(notification_type, notification_type.value)


def is_urgent(event_type: str) -> bool:
    """Whether an event type bypasses quiet hours."""
    return event_type in URGENT_EVENT_TYPES


def default_timezone_name() -> str:
    """The configured default timezone for quiet hours."""
    return get_settings().QUIET_HOURS_DEFAULT_TZ or "UTC"


def load_zone(name: str | None) -> ZoneInfo:
    """A ZoneInfo for ``name``, falling back to the default, then to UTC."""
    for candidate in (name, default_timezone_name(), "UTC"):
        if not candidate:
            continue
        try:
            return ZoneInfo(candidate)
        except (ZoneInfoNotFoundError, ValueError):
            logger.warning("Unknown timezone %r for quiet hours; falling back", candidate)
    return ZoneInfo("UTC")  # pragma: no cover - UTC always exists


def is_valid_timezone(name: str) -> bool:
    """Whether ``name`` is an IANA timezone this host knows."""
    try:
        ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError):
        return False
    return True


@dataclass(frozen=True)
class QuietHours:
    """A daily quiet window in a timezone. ``start == end`` is not allowed."""

    start: time
    end: time
    tz: ZoneInfo

    def contains(self, now: datetime) -> bool:
        """Whether the instant ``now`` (aware) falls inside the window."""
        local = now.astimezone(self.tz).time().replace(tzinfo=None)
        if self.start < self.end:
            return self.start <= local < self.end
        # The window crosses midnight, e.g. 22:00 -> 07:00.
        return local >= self.start or local < self.end

    def ends_after(self, now: datetime) -> datetime:
        """The first instant after ``now`` at which the window is over (UTC).

        Computed in local wall-clock time, so a DST change between now and the
        end is honoured (07:00 local stays 07:00 local).
        """
        local_now = now.astimezone(self.tz)
        candidate = datetime.combine(local_now.date(), self.end, tzinfo=self.tz)
        if candidate <= local_now:
            candidate = datetime.combine(local_now.date() + timedelta(days=1), self.end, tzinfo=self.tz)
        return candidate.astimezone(UTC)


@dataclass
class DeliveryPolicy:
    """Everything delivery needs to know about one user's preferences."""

    # (channel, category) -> enabled, for the rows that exist.
    choices: dict[tuple[NotificationChannel, str], bool] = field(default_factory=dict)
    quiet_hours: QuietHours | None = None

    def channel_enabled(self, channel: NotificationChannel, event_type: str) -> bool:
        """Opt-out model: enabled unless a row says otherwise."""
        return self.choices.get((channel, event_type), True)

    def defer_until(self, event_type: str, now: datetime | None = None) -> datetime | None:
        """When to deliver a notification created at ``now``; None = now."""
        if self.quiet_hours is None or is_urgent(event_type):
            return None
        now = now or datetime.now(UTC)
        if not self.quiet_hours.contains(now):
            return None
        return self.quiet_hours.ends_after(now)


async def load_preference_rows(db: AsyncSession, user_id: UUID) -> list[NotificationPreference]:
    """Every preference row of one user (event rows and the settings row)."""
    result = await db.execute(select(NotificationPreference).where(NotificationPreference.user_id == user_id))
    return list(result.scalars().all())


def build_policy(rows: list[NotificationPreference]) -> DeliveryPolicy:
    """Turn a user's preference rows into a DeliveryPolicy."""
    policy = DeliveryPolicy()
    for row in rows:
        if row.category == USER_SETTINGS_CATEGORY:
            if row.quiet_hours_start is not None and row.quiet_hours_end is not None:
                if row.quiet_hours_start != row.quiet_hours_end:
                    policy.quiet_hours = QuietHours(
                        start=row.quiet_hours_start,
                        end=row.quiet_hours_end,
                        tz=load_zone(row.timezone),
                    )
            continue
        policy.choices[(NotificationChannel(row.channel), row.category)] = bool(row.enabled)
    return policy


async def load_policy(db: AsyncSession, user_id: UUID) -> DeliveryPolicy:
    """Read one user's delivery policy from the notification_preferences table."""
    return build_policy(await load_preference_rows(db, user_id))
