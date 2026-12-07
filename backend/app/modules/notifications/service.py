"""Core business logic for the notification service.

Handles in-app notification CRUD, user preference management, and
dispatches email notifications via the SMTP channel for relevant
notification types.
"""

from __future__ import annotations

import logging
import smtplib
from datetime import UTC, datetime
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.tenant import get_current_org
from app.modules.notifications.delivery import (
    USER_SETTINGS_CATEGORY,
    load_policy,
    resolve_event_type,
)
from app.modules.notifications.email_channel import send_template_email
from app.modules.notifications.models import (
    Notification,
    NotificationChannel,
    NotificationPreference,
    NotificationType,
)
from app.modules.notifications.schemas import (
    CreateNotification,
    PreferenceItem,
)

# Imported at module level so that any process importing this service (the
# worker does, through app.tasks.advertising) registers the deferred task.
from app.modules.notifications.tasks import deliver_deferred_task

logger = logging.getLogger(__name__)

# ---------------------------------------------------------------------------
# Mapping: notification type -> email template name
# ---------------------------------------------------------------------------
# Only notification types listed here trigger an email dispatch.  Types that
# are purely informational (INFO, SUCCESS, WARNING, ERROR) are in-app only by
# default.
_TYPE_TO_EMAIL_TEMPLATE: dict[NotificationType, str] = {
    NotificationType.TEAM_INVITE: "invitation",
    NotificationType.AI_COMPLETE: "report_ready",
    NotificationType.PUBLISH_STATUS: "report_ready",
}


# ---------------------------------------------------------------------------
# Notification CRUD
# ---------------------------------------------------------------------------


async def create_notification(
    db: AsyncSession,
    payload: CreateNotification,
    *,
    recipient_email: str | None = None,
    email_context: dict[str, Any] | None = None,
    now: datetime | None = None,
) -> Notification:
    """Create a notification and deliver it on the channels the user allows.

    Delivery reads the user's preferences from the ``notification_preferences``
    table (decision D-8; see ``delivery.py``):

    * ``in_app`` opted out for this event type -> no inbox row is written and
      nothing is pushed. The returned ``Notification`` is then transient (it
      has an ``id`` but was never added to the session).
    * ``email`` opted out -> no email.
    * Inside the user's quiet hours, a non-urgent notification is deferred:
      the inbox row is written with ``deferred_until`` set, and its live push
      and email are scheduled (``notifications.deliver_deferred``) for the end
      of the window. Urgent event types (security alerts) go out at once.

    Args:
        db: Active database session.
        payload: Notification data.
        recipient_email: If provided (and email dispatch is appropriate),
            an email will be sent to this address.
        email_context: Extra template context values for the email.
        now: The current instant (tests); defaults to the wall clock.
    """
    event_type = resolve_event_type(payload.type, payload.event_type)
    policy = await load_policy(db, payload.user_id)
    defer_until = policy.defer_until(event_type, now)
    in_app = policy.channel_enabled(NotificationChannel.IN_APP, event_type)
    email_wanted = (
        bool(recipient_email)
        and payload.type in _TYPE_TO_EMAIL_TEMPLATE
        and policy.channel_enabled(NotificationChannel.EMAIL, event_type)
    )

    notification = Notification(
        id=uuid4(),
        user_id=payload.user_id,
        org_id=payload.org_id,
        type=payload.type,
        title=payload.title,
        message=payload.message,
        data=payload.data,
        event_type=event_type,
        deferred_until=defer_until if (in_app or email_wanted) else None,
    )

    if not in_app:
        logger.info("In-app channel disabled by user %s for %s; no inbox row.", payload.user_id, event_type)
    else:
        db.add(notification)
        await db.flush()
        await db.refresh(notification)

    if defer_until is not None and (in_app or email_wanted):
        _schedule_deferred(
            notification,
            defer_until,
            push=in_app,
            recipient_email=recipient_email if email_wanted else None,
            email_context=email_context,
        )
        return notification

    if in_app:
        # --- WebSocket push (best-effort, never blocks the caller) -------
        await _push_websocket_event(notification)

    if email_wanted:
        await _send_notification_email(notification, recipient_email, email_context)

    return notification


def _schedule_deferred(
    notification: Notification,
    eta: datetime,
    *,
    push: bool,
    recipient_email: str | None,
    email_context: dict[str, Any] | None,
) -> None:
    """Queue the deferred delivery for ``eta`` (end of quiet hours)."""
    logger.info(
        "Notification %s for user %s deferred by quiet hours until %s",
        notification.id,
        notification.user_id,
        eta.isoformat(),
    )
    deliver_deferred_task.apply_async(
        kwargs={
            "notification": _snapshot(notification),
            "push": push,
            "recipient_email": recipient_email,
            "email_context": email_context,
        },
        eta=eta,
    )


def _snapshot(notification: Notification) -> dict[str, Any]:
    """The JSON-safe fields the deferred task needs to deliver a notification.

    Carried in the task because a notification whose in-app channel is off has
    no row to reload.
    """
    return {
        "id": str(notification.id),
        "user_id": str(notification.user_id),
        "org_id": str(notification.org_id),
        "type": notification.type.value,
        "title": notification.title,
        "message": notification.message,
        "data": notification.data,
        "event_type": notification.event_type,
    }


async def deliver_deferred(
    db: AsyncSession,
    snapshot: dict[str, Any],
    *,
    push: bool,
    recipient_email: str | None,
    email_context: dict[str, Any] | None,
    now: datetime | None = None,
) -> str:
    """Deliver a notification that quiet hours held back.

    Re-reads the user's preferences first: a channel the user switched off in
    the meantime is not delivered, and if the user's quiet hours moved so that
    ``now`` is still inside them, the delivery is rescheduled. Idempotent: if
    the inbox row says it was already delivered (``deferred_until`` cleared),
    nothing is sent again.

    Returns ``"delivered"``, ``"rescheduled"``, ``"already_delivered"`` or
    ``"skipped"``.
    """
    notification_id = UUID(snapshot["id"])
    row = (
        await db.execute(
            select(Notification).where(
                Notification.id == notification_id, Notification.org_id == UUID(snapshot["org_id"])
            )
        )
    ).scalar_one_or_none()
    if push and row is None:
        # The inbox row is gone (deleted by the user); nothing to push.
        push = False
    if row is not None and row.deferred_until is None:
        return "already_delivered"

    notification = row or Notification(
        id=notification_id,
        user_id=UUID(snapshot["user_id"]),
        org_id=UUID(snapshot["org_id"]),
        type=NotificationType(snapshot["type"]),
        title=snapshot["title"],
        message=snapshot["message"],
        data=snapshot.get("data"),
        event_type=snapshot.get("event_type"),
    )
    event_type = notification.event_type or resolve_event_type(notification.type, None)
    policy = await load_policy(db, notification.user_id)

    still_quiet_until = policy.defer_until(event_type, now)
    if still_quiet_until is not None:
        if row is not None:
            row.deferred_until = still_quiet_until
            await db.flush()
        _schedule_deferred(
            notification,
            still_quiet_until,
            push=push,
            recipient_email=recipient_email,
            email_context=email_context,
        )
        return "rescheduled"

    if row is not None:
        row.deferred_until = None
        await db.flush()

    delivered = False
    if push and policy.channel_enabled(NotificationChannel.IN_APP, event_type):
        await _push_websocket_event(notification)
        delivered = True
    if recipient_email and policy.channel_enabled(NotificationChannel.EMAIL, event_type):
        await _send_notification_email(notification, recipient_email, email_context)
        delivered = True
    return "delivered" if delivered else "skipped"


async def _push_websocket_event(notification: Notification) -> None:
    """Publish a ``notification.created`` event to the realtime channel.

    We broadcast on the AGENTS channel keyed by org_id so clients listening
    on ``/ws/agents/{org_id}`` receive unread-count/popover updates.
    Failures are swallowed -- notifications persist regardless.
    """
    try:
        from app.modules.realtime.router import manager as ws_manager
        from app.modules.realtime.schemas import WSChannel

        await ws_manager.broadcast(
            WSChannel.AGENTS,
            str(notification.org_id),
            {
                "type": "notification.created",
                "data": {
                    "id": str(notification.id),
                    "user_id": str(notification.user_id),
                    "type": notification.type.value if hasattr(notification.type, "value") else str(notification.type),
                    "title": notification.title,
                    "message": notification.message,
                },
            },
        )
    except Exception as exc:
        logger.debug("notification WS push failed: %s", exc)


async def _send_notification_email(
    notification: Notification,
    recipient_email: str | None,
    extra_context: dict[str, Any] | None,
) -> None:
    """Send the templated email for a notification (preferences already checked).

    Failures are logged but never propagated -- email is a best-effort
    side-channel.
    """
    template_name = _TYPE_TO_EMAIL_TEMPLATE.get(notification.type)
    if not recipient_email or template_name is None:
        return

    context: dict[str, Any] = {
        "title": notification.title,
        "message": notification.message,
        **(notification.data or {}),
        **(extra_context or {}),
    }

    try:
        sent = await send_template_email(
            to=recipient_email,
            template_name=template_name,
            context=context,
        )
        if sent:
            logger.info("Email dispatched for notification %s (template=%s)", notification.id, template_name)
        else:
            logger.warning(
                "Email not sent for notification %s (template=%s). SMTP may not be configured.",
                notification.id,
                template_name,
            )
    except (smtplib.SMTPException, OSError) as exc:
        logger.error(
            "SMTP/network error sending email for notification %s: %s",
            notification.id,
            exc,
        )
    except ValueError as exc:
        logger.error(
            "Invalid email template or parameters for notification %s: %s",
            notification.id,
            exc,
        )


async def list_notifications(
    db: AsyncSession,
    user_id: UUID,
    *,
    cursor: str | None = None,
    limit: int = 20,
) -> tuple[list[Notification], str | None, bool]:
    """Return a paginated list of notifications for the user.

    Uses cursor-based pagination keyed on ``created_at``.

    Returns:
        Tuple of (items, next_cursor, has_more).
    """
    query = select(Notification).where(Notification.user_id == user_id).order_by(Notification.created_at.desc())

    if cursor:
        cursor_dt = datetime.fromisoformat(cursor)
        query = query.where(Notification.created_at < cursor_dt)

    # Fetch one extra to determine has_more
    query = query.limit(limit + 1)

    result = await db.execute(query)
    rows = list(result.scalars().all())

    has_more = len(rows) > limit
    items = rows[:limit]
    next_cursor: str | None = None
    if has_more and items:
        next_cursor = items[-1].created_at.isoformat()

    return items, next_cursor, has_more


async def get_unread_count(db: AsyncSession, user_id: UUID) -> int:
    """Return the number of unread notifications for a user."""
    result = await db.execute(
        select(func.count())
        .select_from(Notification)
        .where(Notification.user_id == user_id, Notification.read_at.is_(None))
    )
    return result.scalar_one()


async def mark_as_read(db: AsyncSession, notification_id: UUID, user_id: UUID) -> Notification:
    """Mark a single notification as read.

    Raises ``AppException`` (404) if the notification does not belong to the user.
    """
    result = await db.execute(
        select(Notification).where(
            Notification.id == notification_id,
            Notification.user_id == user_id,
        )
    )
    notification = result.scalar_one_or_none()
    if notification is None:
        raise AppException(
            status_code=404,
            code="NOTIFICATION_NOT_FOUND",
            message="Notification not found",
        )
    notification.read_at = datetime.now(UTC)
    await db.flush()
    await db.refresh(notification)
    return notification


async def mark_all_as_read(db: AsyncSession, user_id: UUID) -> int:
    """Mark every unread notification for the user as read.

    Returns the number of notifications that were updated.
    """
    stmt = update(Notification).where(Notification.user_id == user_id, Notification.read_at.is_(None))
    # Notification is a tenant table (Q-01): a bulk UPDATE must name org_id.
    # Inside a request the org is the caller's; with no context and no bypass
    # the guard refuses the statement rather than touching every org.
    org_id = get_current_org()
    if org_id is not None:
        stmt = stmt.where(Notification.org_id == org_id)
    result = await db.execute(stmt.values(read_at=datetime.now(UTC)))
    return result.rowcount  # type: ignore[return-value]


# ---------------------------------------------------------------------------
# Preference management
# ---------------------------------------------------------------------------


async def get_preferences(
    db: AsyncSession,
    user_id: UUID,
) -> list[NotificationPreference]:
    """Return all per-event notification preferences for a user.

    The per-user settings row (quiet hours) is not a preference toggle and is
    left out.
    """
    result = await db.execute(
        select(NotificationPreference).where(
            NotificationPreference.user_id == user_id,
            NotificationPreference.category != USER_SETTINGS_CATEGORY,
        )
    )
    return list(result.scalars().all())


async def upsert_preferences(
    db: AsyncSession,
    user_id: UUID,
    items: list[PreferenceItem],
) -> list[NotificationPreference]:
    """Create or update notification preferences for a user.

    For each item in ``items`` the method will either create a new row or
    update the existing one (matched on the unique constraint
    ``(user_id, channel, category)``).

    Returns the full list of preferences after the upsert.
    """
    for item in items:
        result = await db.execute(
            select(NotificationPreference).where(
                NotificationPreference.user_id == user_id,
                NotificationPreference.channel == item.channel,
                NotificationPreference.category == item.category,
            )
        )
        existing = result.scalar_one_or_none()
        if existing:
            existing.enabled = item.enabled
        else:
            pref = NotificationPreference(
                user_id=user_id,
                channel=item.channel,
                category=item.category,
                enabled=item.enabled,
            )
            db.add(pref)

    await db.flush()
    return await get_preferences(db, user_id)


async def is_preference_enabled(
    db: AsyncSession,
    user_id: UUID,
    channel: NotificationChannel,
    category: str,
) -> bool:
    """Check whether a specific notification preference is enabled.

    Defaults to ``True`` when no explicit preference row exists (opt-out model).
    """
    result = await db.execute(
        select(NotificationPreference.enabled).where(
            NotificationPreference.user_id == user_id,
            NotificationPreference.channel == channel,
            NotificationPreference.category == category,
        )
    )
    row = result.scalar_one_or_none()
    return row if row is not None else True


# ---------------------------------------------------------------------------
# Direct email dispatch helpers
# ---------------------------------------------------------------------------
# These are convenience wrappers for emails that are triggered outside of the
# normal notification-creation flow (e.g., auth events).


async def send_welcome_email(
    to: str,
    *,
    name: str = "there",
    dashboard_url: str = "#",
) -> bool:
    """Send the welcome email to a newly registered user."""
    return await send_template_email(
        to=to,
        template_name="welcome",
        context={"name": name, "dashboard_url": dashboard_url},
    )


async def send_password_reset_email(
    to: str,
    *,
    name: str = "there",
    reset_url: str,
    expiry_hours: int | str = 24,
) -> bool:
    """Send a password-reset email."""
    return await send_template_email(
        to=to,
        template_name="password_reset",
        context={
            "name": name,
            "reset_url": reset_url,
            "expiry_hours": str(expiry_hours),
        },
    )


async def send_invitation_email(
    to: str,
    *,
    name: str = "there",
    org_name: str,
    role: str = "member",
    invite_url: str,
    expiry_days: int | str = 7,
) -> bool:
    """Send an organization invitation email."""
    return await send_template_email(
        to=to,
        template_name="invitation",
        context={
            "name": name,
            "org_name": org_name,
            "role": role,
            "invite_url": invite_url,
            "expiry_days": str(expiry_days),
        },
    )


async def send_report_ready_email(
    to: str,
    *,
    name: str = "there",
    report_name: str,
    download_url: str,
    expiry_days: int | str = 7,
) -> bool:
    """Send a report-ready-for-download email."""
    return await send_template_email(
        to=to,
        template_name="report_ready",
        context={
            "name": name,
            "report_name": report_name,
            "download_url": download_url,
            "expiry_days": str(expiry_days),
        },
    )
