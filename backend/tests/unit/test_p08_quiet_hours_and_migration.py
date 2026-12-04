"""P-08: quiet-hours/timezone arithmetic, the 037 JSON copy, and the deferred task."""

from __future__ import annotations

import importlib.util
from datetime import UTC, datetime, time
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest

from app.modules.notifications.delivery import (
    USER_SETTINGS_CATEGORY,
    DeliveryPolicy,
    QuietHours,
    build_policy,
    is_urgent,
    is_valid_timezone,
    load_zone,
    resolve_event_type,
)
from app.modules.notifications.models import NotificationChannel, NotificationType

NY = ZoneInfo("America/New_York")


# ---------------------------------------------------------------------------
# QuietHours
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    ("local", "inside"),
    [
        (time(21, 59), False),
        (time(22, 0), True),
        (time(23, 59), True),
        (time(0, 0), True),
        (time(6, 59), True),
        (time(7, 0), False),
        (time(12, 0), False),
    ],
)
def test_window_crossing_midnight(local, inside):
    qh = QuietHours(start=time(22, 0), end=time(7, 0), tz=NY)
    assert qh.contains(datetime.combine(datetime(2026, 7, 1).date(), local, tzinfo=NY)) is inside


def test_window_within_one_day():
    qh = QuietHours(start=time(13, 0), end=time(14, 0), tz=UTC)  # type: ignore[arg-type]
    assert qh.contains(datetime(2026, 1, 1, 13, 30, tzinfo=UTC))
    assert not qh.contains(datetime(2026, 1, 1, 14, 0, tzinfo=UTC))
    assert not qh.contains(datetime(2026, 1, 1, 12, 59, tzinfo=UTC))


def test_end_is_today_when_before_end_and_tomorrow_when_after_start():
    qh = QuietHours(start=time(22, 0), end=time(7, 0), tz=NY)
    early = datetime(2026, 7, 1, 3, 0, tzinfo=NY)
    late = datetime(2026, 7, 1, 23, 0, tzinfo=NY)
    assert qh.ends_after(early) == datetime(2026, 7, 1, 11, 0, tzinfo=UTC)  # EDT = UTC-4
    assert qh.ends_after(late) == datetime(2026, 7, 2, 11, 0, tzinfo=UTC)


def test_end_across_a_dst_change_stays_at_local_wall_clock():
    # US clocks spring forward at 02:00 on 2026-03-08. 07:00 local that day is
    # EDT (UTC-4), although "now" (the evening before) is EST (UTC-5).
    qh = QuietHours(start=time(22, 0), end=time(7, 0), tz=NY)
    now = datetime(2026, 3, 7, 23, 0, tzinfo=NY)
    assert now.utcoffset().total_seconds() == -5 * 3600
    assert qh.ends_after(now) == datetime(2026, 3, 8, 11, 0, tzinfo=UTC)


def test_end_is_returned_in_utc():
    qh = QuietHours(start=time(22, 0), end=time(7, 0), tz=ZoneInfo("Asia/Kolkata"))
    end = qh.ends_after(datetime(2026, 7, 1, 20, 0, tzinfo=UTC))  # 01:30 IST on 2 July
    assert end.tzinfo == UTC
    assert end == datetime(2026, 7, 2, 1, 30, tzinfo=UTC)


# ---------------------------------------------------------------------------
# Policy
# ---------------------------------------------------------------------------


def _row(channel, category, enabled=True, start=None, end=None, tz=None):
    return SimpleNamespace(
        channel=channel,
        category=category,
        enabled=enabled,
        quiet_hours_start=start,
        quiet_hours_end=end,
        timezone=tz,
    )


def test_policy_from_rows():
    policy = build_policy(
        [
            _row(NotificationChannel.EMAIL, "book_published", False),
            _row(
                NotificationChannel.IN_APP, USER_SETTINGS_CATEGORY, start=time(22), end=time(7), tz="America/New_York"
            ),
        ]
    )
    assert not policy.channel_enabled(NotificationChannel.EMAIL, "book_published")
    assert policy.channel_enabled(NotificationChannel.IN_APP, "book_published")
    assert policy.channel_enabled(NotificationChannel.EMAIL, "weekly_digest")
    assert policy.quiet_hours is not None and policy.quiet_hours.tz == NY


def test_policy_ignores_half_or_empty_quiet_hours():
    assert build_policy([_row("in_app", USER_SETTINGS_CATEGORY, start=time(22))]).quiet_hours is None
    assert build_policy([_row("in_app", USER_SETTINGS_CATEGORY, start=time(7), end=time(7))]).quiet_hours is None


def test_urgent_is_never_deferred():
    policy = DeliveryPolicy(quiet_hours=QuietHours(time(0, 0), time(23, 59), NY))
    now = datetime(2026, 7, 1, 12, 0, tzinfo=NY)
    assert policy.defer_until("security_alert", now) is None
    assert policy.defer_until("weekly_digest", now) is not None
    assert DeliveryPolicy().defer_until("weekly_digest", now) is None


def test_event_type_resolution_and_urgency():
    assert resolve_event_type(NotificationType.PUBLISH_STATUS, None) == "book_published"
    assert resolve_event_type(NotificationType.AI_COMPLETE, None) == "ai_task_completed"
    assert resolve_event_type(NotificationType.INFO, None) == "info"
    assert resolve_event_type(NotificationType.WARNING, "security_alert") == "security_alert"
    assert is_urgent("security_alert") and not is_urgent("book_published")


def test_unknown_timezone_falls_back_to_default():
    assert not is_valid_timezone("Nowhere/Land")
    assert is_valid_timezone("Europe/Berlin")
    assert load_zone("Nowhere/Land") == ZoneInfo("UTC")
    assert load_zone(None) == ZoneInfo("UTC")


# ---------------------------------------------------------------------------
# Migration 037: JSON -> rows
# ---------------------------------------------------------------------------


def _migration():
    path = Path(__file__).resolve().parents[2] / "migrations" / "versions" / "037_notification_preferences_one_store.py"
    spec = importlib.util.spec_from_file_location("migration_037", path)
    assert spec and spec.loader
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_migration_keeps_its_slot_revision():
    m = _migration()
    assert (m.revision, m.down_revision) == ("037_slot_11", "036_slot_10")


def test_migration_copies_event_keyed_json():
    m = _migration()
    got = m.extract_choices({"book_published": {"email": False, "in_app": True}, "weekly_digest": {"sms": True}})
    assert sorted(got) == [("email", "book_published", False), ("in_app", "book_published", True)]


def test_migration_copies_channel_keyed_json():
    m = _migration()
    got = m.extract_choices({"email": {"book_published": True}, "push": {"book_published": False}})
    assert sorted(got) == [("email", "book_published", True), ("push", "book_published", False)]


def test_migration_skips_garbage():
    m = _migration()
    assert m.extract_choices(None) == []
    assert m.extract_choices("not json") == []
    assert m.extract_choices('{"book_published": {"email": false}}') == [("email", "book_published", False)]
    assert m.extract_choices({"_settings": {"email": False}, "x" * 101: {"email": False}, "a": {"email": "no"}}) == []
    assert m._parse_time("22:00") == time(22, 0)
    assert m._parse_time("7pm") is None
    assert m._parse_time(None) is None


# ---------------------------------------------------------------------------
# The Celery task wrapper
# ---------------------------------------------------------------------------


class _Session:
    def __init__(self):
        self.commit = AsyncMock()

    async def __aenter__(self):
        return self

    async def __aexit__(self, *exc):
        return False


def test_deferred_task_runs_delivery_and_commits():
    from app.modules.notifications.tasks import deliver_deferred_task

    session = _Session()
    with (
        patch("app.database.async_session", return_value=session),
        patch("app.modules.notifications.service.deliver_deferred", new=AsyncMock(return_value="delivered")) as deliver,
    ):
        result = deliver_deferred_task.run({"id": "abc"}, push=False, recipient_email="o@x.test")
    assert result == {"notification_id": "abc", "outcome": "delivered"}
    assert deliver.await_args.kwargs == {"push": False, "recipient_email": "o@x.test", "email_context": None}
    session.commit.assert_awaited_once()


def test_deferred_task_is_registered_under_its_name():
    import app.modules.notifications.service  # noqa: F401  (registers the task)
    from app.tasks import celery_app

    assert "notifications.deliver_deferred" in celery_app.tasks
