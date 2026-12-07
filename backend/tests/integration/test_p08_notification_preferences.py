"""P-08 (T-026, decision D-8): notification preferences live in one store.

Settings writes the ``notification_preferences`` table; delivery reads it. On
main, settings wrote ``users.preferences`` JSON that delivery never read, so
an opt-out made on the settings page changed nothing -- the first tests here
fail on main for exactly that reason.
"""

from __future__ import annotations

from datetime import UTC, datetime
from unittest.mock import AsyncMock, patch
from zoneinfo import ZoneInfo

import pytest
from sqlalchemy import select

from app.models.user import User
from app.modules.notifications import service
from app.modules.notifications.models import Notification, NotificationPreference, NotificationType
from app.modules.notifications.schemas import CreateNotification

# Q-01: these tables are tenant tables now; the module calls services and
# reads rows directly with explicit org ids, outside any request.
pytestmark = pytest.mark.usefixtures("tenant_bypass")


URL = "/api/v1/settings/notifications"
NY = ZoneInfo("America/New_York")


def _utc(value: datetime | None) -> datetime | None:
    """SQLite hands timestamps back naive (Postgres keeps the zone); they are UTC."""
    if value is not None and value.tzinfo is None:
        return value.replace(tzinfo=UTC)
    return value


def _publish(tenant, **kw) -> CreateNotification:
    return CreateNotification(
        user_id=tenant.user_id,
        org_id=tenant.org_id,
        type=kw.pop("type", NotificationType.PUBLISH_STATUS),
        title="Your book is live",
        message="It went out.",
        **kw,
    )


@pytest.fixture
def mailer():
    with patch("app.modules.notifications.service.send_template_email", new_callable=AsyncMock) as send:
        send.return_value = True
        yield send


@pytest.fixture
def scheduler():
    with patch.object(service.deliver_deferred_task, "apply_async") as apply_async:
        yield apply_async


@pytest.fixture
def ws_push():
    with patch("app.modules.notifications.service._push_websocket_event", new_callable=AsyncMock) as push:
        yield push


# ---------------------------------------------------------------------------
# The bug: an opt-out set in settings must stop delivery on that channel
# ---------------------------------------------------------------------------


async def test_email_opt_out_in_settings_stops_the_email(client, db_session, org_a, mailer, ws_push):
    resp = await client.patch(URL, json={"preferences": {"book_published": {"email": False}}}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text

    await service.create_notification(db_session, _publish(org_a), recipient_email="owner@org-a.test")

    mailer.assert_not_awaited()
    # The in-app channel was left on: the inbox row exists and was pushed.
    rows = (await db_session.execute(select(Notification).where(Notification.user_id == org_a.user_id))).scalars()
    assert [n.event_type for n in rows] == ["book_published"]
    ws_push.assert_awaited_once()


async def test_in_app_opt_out_writes_no_inbox_row_but_email_still_goes(client, db_session, org_a, mailer, ws_push):
    resp = await client.patch(URL, json={"preferences": {"book_published": {"in_app": False}}}, headers=org_a.headers)
    assert resp.status_code == 200, resp.text

    returned = await service.create_notification(db_session, _publish(org_a), recipient_email="owner@org-a.test")

    assert returned.id is not None
    count = (await db_session.execute(select(Notification).where(Notification.user_id == org_a.user_id))).all()
    assert count == []
    ws_push.assert_not_awaited()
    mailer.assert_awaited_once()


async def test_no_preferences_means_everything_is_delivered(db_session, org_a, mailer, ws_push):
    await service.create_notification(db_session, _publish(org_a), recipient_email="owner@org-a.test")
    mailer.assert_awaited_once()
    ws_push.assert_awaited_once()


# ---------------------------------------------------------------------------
# The settings API reads and writes the table, and reports the real state
# ---------------------------------------------------------------------------


async def test_get_reports_effective_defaults_for_every_event(client, org_a):
    resp = await client.get(URL, headers=org_a.headers)
    assert resp.status_code == 200
    body = resp.json()
    assert body["preferences"]["book_published"] == {"email": True, "in_app": True}
    assert body["preferences"]["security_alert"] == {"email": True, "in_app": True}
    assert body["quiet_hours_start"] is None and body["quiet_hours_end"] is None
    assert body["timezone"] == "UTC"
    assert body["urgent_event_types"] == ["security_alert"]


async def test_patch_writes_rows_not_user_json(client, db_session, org_a):
    resp = await client.patch(
        URL,
        json={
            "preferences": {"weekly_digest": {"email": False, "in_app": True}},
            "quiet_hours_start": "22:00",
            "quiet_hours_end": "07:00",
            "timezone": "America/New_York",
        },
        headers=org_a.headers,
    )
    assert resp.status_code == 200, resp.text
    body = resp.json()
    assert body["preferences"]["weekly_digest"] == {"email": False, "in_app": True}
    assert body["preferences"]["book_published"] == {"email": True, "in_app": True}
    assert (body["quiet_hours_start"], body["quiet_hours_end"], body["timezone"]) == (
        "22:00",
        "07:00",
        "America/New_York",
    )

    rows = (
        await db_session.execute(select(NotificationPreference).where(NotificationPreference.user_id == org_a.user_id))
    ).scalars()
    got = {(r.channel.value, r.category): r.enabled for r in rows if r.category != "_settings"}
    assert got == {("email", "weekly_digest"): False, ("in_app", "weekly_digest"): True}

    user = (await db_session.execute(select(User).where(User.id == org_a.user_id))).scalar_one()
    await db_session.refresh(user)
    assert "notifications" not in (user.preferences or {})  # deprecated key: not written


async def test_patch_is_a_merge_and_round_trips(client, org_a):
    await client.patch(URL, json={"preferences": {"new_review": {"email": False}}}, headers=org_a.headers)
    await client.patch(URL, json={"preferences": {"bsr_change": {"in_app": False}}}, headers=org_a.headers)
    body = (await client.get(URL, headers=org_a.headers)).json()
    assert body["preferences"]["new_review"] == {"email": False, "in_app": True}
    assert body["preferences"]["bsr_change"] == {"email": True, "in_app": False}
    # Toggling back updates the same row.
    await client.patch(URL, json={"preferences": {"new_review": {"email": True}}}, headers=org_a.headers)
    body = (await client.get(URL, headers=org_a.headers)).json()
    assert body["preferences"]["new_review"]["email"] is True


async def test_quiet_hours_can_be_cleared(client, org_a):
    await client.patch(URL, json={"quiet_hours_start": "21:30", "quiet_hours_end": "06:00"}, headers=org_a.headers)
    resp = await client.patch(URL, json={"quiet_hours_start": "", "quiet_hours_end": None}, headers=org_a.headers)
    assert resp.status_code == 200
    assert resp.json()["quiet_hours_start"] is None
    assert resp.json()["quiet_hours_end"] is None


@pytest.mark.parametrize(
    "body",
    [
        {"preferences": {"not_an_event": {"email": False}}},
        {"preferences": {"book_published": {"sms": False}}},
        {"quiet_hours_start": "25:00", "quiet_hours_end": "07:00"},
        {"quiet_hours_start": "22:00"},  # only one end of the window
        {"quiet_hours_start": "07:00", "quiet_hours_end": "07:00"},
        {"timezone": "Mars/Olympus_Mons"},
    ],
)
async def test_invalid_updates_are_refused(client, org_a, body):
    resp = await client.patch(URL, json=body, headers=org_a.headers)
    assert resp.status_code == 422, resp.text


async def test_settings_require_authentication(client):
    assert (await client.get(URL)).status_code in (401, 403)
    assert (await client.patch(URL, json={})).status_code in (401, 403)


# ---------------------------------------------------------------------------
# Two users: B can neither read nor change A's preferences
# ---------------------------------------------------------------------------


async def test_user_b_cannot_read_user_a_preferences(client, org_a, org_b):
    await client.patch(
        URL,
        json={
            "preferences": {"book_published": {"email": False}},
            "quiet_hours_start": "22:00",
            "quiet_hours_end": "07:00",
        },
        headers=org_a.headers,
    )
    body = (await client.get(URL, headers=org_b.headers)).json()
    assert body["preferences"]["book_published"] == {"email": True, "in_app": True}
    assert body["quiet_hours_start"] is None


async def test_user_b_cannot_modify_user_a_preferences(client, db_session, org_a, org_b, mailer, ws_push):
    await client.patch(URL, json={"preferences": {"book_published": {"email": False}}}, headers=org_a.headers)
    # B's PATCH applies to B only, whatever it contains.
    resp = await client.patch(
        URL, json={"preferences": {"book_published": {"email": True}}, "timezone": "Asia/Tokyo"}, headers=org_b.headers
    )
    assert resp.status_code == 200

    body_a = (await client.get(URL, headers=org_a.headers)).json()
    assert body_a["preferences"]["book_published"]["email"] is False
    assert body_a["timezone"] == "UTC"

    # And A's opt-out still governs A's delivery; B's choice governs B's.
    await service.create_notification(db_session, _publish(org_a), recipient_email="owner@org-a.test")
    mailer.assert_not_awaited()
    await service.create_notification(db_session, _publish(org_b), recipient_email="owner@org-b.test")
    mailer.assert_awaited_once()


async def test_legacy_preferences_endpoint_hides_the_settings_row(client, org_a):
    await client.patch(URL, json={"quiet_hours_start": "22:00", "quiet_hours_end": "07:00"}, headers=org_a.headers)
    resp = await client.get("/api/v1/notifications/preferences", headers=org_a.headers)
    assert resp.status_code == 200
    assert all(p["category"] != "_settings" for p in resp.json())

    resp = await client.patch(
        "/api/v1/notifications/preferences",
        json={"preferences": [{"channel": "in_app", "category": "_settings", "enabled": False}]},
        headers=org_a.headers,
    )
    assert resp.status_code == 422


# ---------------------------------------------------------------------------
# Quiet hours in delivery
# ---------------------------------------------------------------------------


async def _quiet_ny(client, tenant) -> None:
    resp = await client.patch(
        URL,
        json={"quiet_hours_start": "22:00", "quiet_hours_end": "07:00", "timezone": "America/New_York"},
        headers=tenant.headers,
    )
    assert resp.status_code == 200, resp.text


async def test_quiet_hours_defer_a_non_urgent_notification(client, db_session, org_a, mailer, ws_push, scheduler):
    await _quiet_ny(client, org_a)
    three_am_ny = datetime(2026, 7, 1, 3, 0, tzinfo=NY)

    n = await service.create_notification(
        db_session, _publish(org_a), recipient_email="owner@org-a.test", now=three_am_ny
    )

    mailer.assert_not_awaited()
    ws_push.assert_not_awaited()
    expected = datetime(2026, 7, 1, 7, 0, tzinfo=NY).astimezone(UTC)
    assert _utc(n.deferred_until) == expected
    scheduler.assert_called_once()
    kwargs = scheduler.call_args.kwargs
    assert kwargs["eta"] == expected
    assert kwargs["kwargs"]["push"] is True
    assert kwargs["kwargs"]["recipient_email"] == "owner@org-a.test"
    assert kwargs["kwargs"]["notification"]["id"] == str(n.id)
    # The inbox row is written (silently) straight away.
    assert (await db_session.execute(select(Notification).where(Notification.id == n.id))).scalar_one()


async def test_quiet_hours_send_an_urgent_notification(client, db_session, org_a, mailer, ws_push, scheduler):
    await _quiet_ny(client, org_a)
    three_am_ny = datetime(2026, 7, 1, 3, 0, tzinfo=NY)

    n = await service.create_notification(
        db_session,
        _publish(org_a, type=NotificationType.TEAM_INVITE, event_type="security_alert"),
        recipient_email="owner@org-a.test",
        now=three_am_ny,
    )

    scheduler.assert_not_called()
    assert n.deferred_until is None
    ws_push.assert_awaited_once()
    mailer.assert_awaited_once()


async def test_outside_quiet_hours_nothing_is_deferred(client, db_session, org_a, mailer, ws_push, scheduler):
    await _quiet_ny(client, org_a)
    noon_ny = datetime(2026, 7, 1, 12, 0, tzinfo=NY)
    await service.create_notification(db_session, _publish(org_a), recipient_email="x@org-a.test", now=noon_ny)
    scheduler.assert_not_called()
    mailer.assert_awaited_once()


async def test_quiet_hours_use_the_users_timezone_not_utc(client, db_session, org_a, mailer, ws_push, scheduler):
    """23:30 UTC is inside a 22:00-07:00 window read in UTC, but it is 19:30 in
    New York -- outside the user's window -- so it is delivered at once."""
    await _quiet_ny(client, org_a)

    at = datetime(2026, 7, 1, 23, 30, tzinfo=UTC)  # 19:30 in New York
    await service.create_notification(db_session, _publish(org_a), recipient_email="x@org-a.test", now=at)
    scheduler.assert_not_called()
    mailer.assert_awaited_once()


async def test_default_timezone_comes_from_settings(client, db_session, org_a, mailer, ws_push, scheduler):
    # No timezone stored: QUIET_HOURS_DEFAULT_TZ applies.
    await client.patch(URL, json={"quiet_hours_start": "22:00", "quiet_hours_end": "07:00"}, headers=org_a.headers)

    class _S:
        QUIET_HOURS_DEFAULT_TZ = "Asia/Tokyo"

    at = datetime(2026, 7, 1, 15, 0, tzinfo=UTC)  # 00:00 on 2 July in Tokyo -> quiet; not quiet in UTC
    with patch("app.modules.notifications.delivery.get_settings", return_value=_S()):
        body = (await client.get(URL, headers=org_a.headers)).json()
        assert body["timezone"] == "Asia/Tokyo"
        n = await service.create_notification(db_session, _publish(org_a), recipient_email="x@org-a.test", now=at)
    assert _utc(n.deferred_until) == datetime(2026, 7, 2, 7, 0, tzinfo=ZoneInfo("Asia/Tokyo")).astimezone(UTC)
    mailer.assert_not_awaited()


# ---------------------------------------------------------------------------
# The deferred delivery itself
# ---------------------------------------------------------------------------


async def _deferred(client, db_session, tenant, scheduler):
    await _quiet_ny(client, tenant)
    n = await service.create_notification(
        db_session, _publish(tenant), recipient_email="o@x.test", now=datetime(2026, 7, 1, 3, 0, tzinfo=NY)
    )
    return n, scheduler.call_args.kwargs["kwargs"]


async def test_deferred_delivery_sends_after_quiet_hours(client, db_session, org_a, mailer, ws_push, scheduler):
    n, task_kwargs = await _deferred(client, db_session, org_a, scheduler)

    outcome = await service.deliver_deferred(
        db_session,
        task_kwargs["notification"],
        push=task_kwargs["push"],
        recipient_email=task_kwargs["recipient_email"],
        email_context=None,
        now=datetime(2026, 7, 1, 7, 0, tzinfo=NY),
    )
    assert outcome == "delivered"
    ws_push.assert_awaited_once()
    mailer.assert_awaited_once()
    await db_session.refresh(n)
    assert n.deferred_until is None

    # Redelivery of the same task (acks_late / visibility timeout) is a no-op.
    again = await service.deliver_deferred(
        db_session, task_kwargs["notification"], push=True, recipient_email="o@x.test", email_context=None
    )
    assert again == "already_delivered"
    mailer.assert_awaited_once()


async def test_deferred_delivery_reschedules_if_still_quiet(client, db_session, org_a, mailer, ws_push, scheduler):
    n, task_kwargs = await _deferred(client, db_session, org_a, scheduler)
    scheduler.reset_mock()

    outcome = await service.deliver_deferred(
        db_session,
        task_kwargs["notification"],
        push=True,
        recipient_email="o@x.test",
        email_context=None,
        now=datetime(2026, 7, 1, 23, 0, tzinfo=NY),
    )
    assert outcome == "rescheduled"
    mailer.assert_not_awaited()
    scheduler.assert_called_once()
    assert scheduler.call_args.kwargs["eta"] == datetime(2026, 7, 2, 7, 0, tzinfo=NY).astimezone(UTC)


async def test_deferred_delivery_honours_an_opt_out_made_meanwhile(
    client, db_session, org_a, mailer, ws_push, scheduler
):
    _n, task_kwargs = await _deferred(client, db_session, org_a, scheduler)
    await client.patch(
        URL, json={"preferences": {"book_published": {"email": False, "in_app": False}}}, headers=org_a.headers
    )

    outcome = await service.deliver_deferred(
        db_session,
        task_kwargs["notification"],
        push=True,
        recipient_email="o@x.test",
        email_context=None,
        now=datetime(2026, 7, 1, 8, 0, tzinfo=NY),
    )
    assert outcome == "skipped"
    mailer.assert_not_awaited()
    ws_push.assert_not_awaited()


async def test_deferred_email_only_when_in_app_is_off(client, db_session, org_a, mailer, ws_push, scheduler):
    await client.patch(URL, json={"preferences": {"book_published": {"in_app": False}}}, headers=org_a.headers)
    _n, task_kwargs = await _deferred(client, db_session, org_a, scheduler)
    assert task_kwargs["push"] is False

    outcome = await service.deliver_deferred(
        db_session,
        task_kwargs["notification"],
        push=False,
        recipient_email="o@x.test",
        email_context=None,
        now=datetime(2026, 7, 1, 8, 0, tzinfo=NY),
    )
    assert outcome == "delivered"
    mailer.assert_awaited_once()
    ws_push.assert_not_awaited()
