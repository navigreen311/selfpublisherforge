"""Schemas for ``/api/v1/settings/notifications`` (P-08, decision D-8).

The shape the settings page has always used, kept:

    {"preferences": {"<event_type>": {"email": bool, "in_app": bool}},
     "quiet_hours_start": "HH:MM" | null, "quiet_hours_end": "HH:MM" | null}

plus two additive response fields: ``timezone`` (the IANA zone the quiet hours
are in) and ``urgent_event_types`` (event types delivered even during quiet
hours). The values now come from the ``notification_preferences`` table.
"""

from __future__ import annotations

import re

from pydantic import BaseModel, Field, field_validator

from app.modules.notifications.delivery import CONFIGURABLE_EVENT_TYPES, is_valid_timezone

# Channel keys accepted per event. ``push`` is stored but has no provider.
ALLOWED_CHANNEL_KEYS = frozenset({"email", "in_app", "push"})

_HHMM = re.compile(r"^([01]\d|2[0-3]):[0-5]\d(:[0-5]\d)?$")


class NotificationSettingsResponse(BaseModel):
    """The user's effective notification settings."""

    preferences: dict[str, dict[str, bool]]
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    timezone: str
    urgent_event_types: list[str] = Field(default_factory=list)


class NotificationSettingsUpdate(BaseModel):
    """A partial update. Omitted fields are left unchanged.

    ``preferences`` merges per event and channel: only the listed toggles
    change. ``quiet_hours_start``/``quiet_hours_end`` set to ``null`` or ``""``
    clear the quiet hours (both must be set, or both cleared).
    """

    preferences: dict[str, dict[str, bool]] | None = None
    quiet_hours_start: str | None = None
    quiet_hours_end: str | None = None
    timezone: str | None = Field(default=None, max_length=64)

    @field_validator("preferences")
    @classmethod
    def _known_events_and_channels(cls, value: dict[str, dict[str, bool]] | None) -> dict[str, dict[str, bool]] | None:
        if value is None:
            return value
        for event, channels in value.items():
            if event not in CONFIGURABLE_EVENT_TYPES:
                raise ValueError(f"unknown event type {event!r}")
            unknown = set(channels) - ALLOWED_CHANNEL_KEYS
            if unknown:
                raise ValueError(f"unknown channel(s) {sorted(unknown)} for {event!r}")
        return value

    @field_validator("quiet_hours_start", "quiet_hours_end")
    @classmethod
    def _hh_mm(cls, value: str | None) -> str | None:
        if value is None or value == "":
            return value
        if not _HHMM.match(value):
            raise ValueError("expected a time as HH:MM")
        return value

    @field_validator("timezone")
    @classmethod
    def _iana_zone(cls, value: str | None) -> str | None:
        if value is None:
            return value
        if not is_valid_timezone(value):
            raise ValueError(f"unknown timezone {value!r}")
        return value
