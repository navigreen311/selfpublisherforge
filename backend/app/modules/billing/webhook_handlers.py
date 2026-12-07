"""
Dedicated Stripe webhook handlers for billing events.

Handles subscription upgrades, downgrades, payment failures, cancellations,
and trial events with notifications and an audit row per Stripe event.

Idempotency (P-19)
------------------
Stripe delivers at least once, and retries concurrently. Two layers:

1. ``claim_event`` — the dispatcher (``service.handle_webhook_event``) first
   INSERTs the event id into ``billing_events`` with ``ON CONFLICT
   (stripe_event_id) DO NOTHING RETURNING id``. Exactly one delivery gets the
   row back and processes the event; on Postgres a racing delivery blocks on
   the unique index until the winner commits, then gets nothing and answers
   "duplicate". A failed handler rolls the claim back with the rest of the
   transaction, so Stripe's retry processes it again.
2. Every handler takes the Stripe ``event_id`` and records its outcome on that
   event's row (``_log_billing_event``). Called again with the same event id
   it finds its own outcome already there and returns without re-applying the
   change or re-sending the notification.

The handlers used to key their audit rows by the *subscription* or *invoice*
id in the unique ``stripe_event_id`` column with ``ON CONFLICT DO NOTHING``,
so the second event about the same subscription (an upgrade after a
creation, a second payment failure on one invoice) was silently dropped — and
the payment-failure counter could never pass 2.
"""

from __future__ import annotations

import logging
import uuid
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select, update
from sqlalchemy.dialects import postgresql, sqlite
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.sql import assert_known_columns
from app.core.tenant import tenant_bypass
from app.models.organization import Organization as _OrgModel
from app.models.user import User, UserRole
from app.modules.billing.models import BillingEvent
from app.modules.billing.plans import get_plan_limits
from app.modules.notifications.models import NotificationType
from app.modules.notifications.schemas import CreateNotification
from app.modules.notifications.service import create_notification
from app.schemas.common import PlanTier

logger = logging.getLogger(__name__)


# ---------------------------------------------------------------------------
# Webhook Event Handlers
# ---------------------------------------------------------------------------


async def handle_subscription_upgrade(
    db: AsyncSession,
    org_id: UUID,
    subscription: dict[str, Any],
    old_tier: PlanTier,
    new_tier: PlanTier,
    *,
    event_id: str | None = None,
) -> None:
    """Handle subscription upgrade to a higher tier.

    - Update org subscription record immediately
    - Grant access to new tier modules
    - Send upgrade confirmation notification
    - Log billing event
    """
    if await _already_applied(db, event_id, "subscription_upgraded"):
        logger.info("Stripe event %s already applied (subscription_upgraded); skipping", event_id)
        return

    logger.info(
        "Processing subscription upgrade for org %s: %s -> %s",
        org_id,
        old_tier.value,
        new_tier.value,
    )

    # Update organization
    status = subscription.get("status", "active")
    current_period_start = None
    current_period_end = None

    if subscription.get("current_period_start"):
        current_period_start = datetime.fromtimestamp(subscription["current_period_start"], tz=UTC)
    if subscription.get("current_period_end"):
        current_period_end = datetime.fromtimestamp(subscription["current_period_end"], tz=UTC)

    await _update_org(
        db,
        org_id,
        {
            "plan_tier": new_tier.value,
            "subscription_status": status,
            "stripe_subscription_id": subscription.get("id"),
            "cancel_at_period_end": subscription.get("cancel_at_period_end", False),
            "current_period_start": current_period_start,
            "current_period_end": current_period_end,
        },
    )

    # Log billing event
    await _log_billing_event(
        db,
        org_id,
        event_type="subscription_upgraded",
        event_data={
            "old_tier": old_tier.value,
            "new_tier": new_tier.value,
            "subscription_id": subscription.get("id"),
        },
        stripe_event_id=event_id,
    )

    # Get org owner for notification
    user_id, user_email = await _get_org_owner(db, org_id)
    if user_id:
        new_limits = get_plan_limits(new_tier)
        await create_notification(
            db,
            payload=CreateNotification(
                user_id=user_id,
                org_id=org_id,
                type=NotificationType.SUCCESS,
                title=f"Upgraded to {new_tier.value.title()} Plan",
                message=(
                    f'Your subscription has been upgraded. You now have access to '
                    f'{new_limits.max_projects or "unlimited"} projects and '
                    f'{new_limits.ai_generations_per_day} AI generations per day.'
                ),
                data={
                    "tier": new_tier.value,
                    "max_projects": new_limits.max_projects,
                    "ai_generations_per_day": new_limits.ai_generations_per_day,
                },
            ),
            recipient_email=user_email,
        )

    logger.info("Subscription upgrade completed for org %s", org_id)


async def handle_subscription_downgrade(
    db: AsyncSession,
    org_id: UUID,
    subscription: dict[str, Any],
    old_tier: PlanTier,
    new_tier: PlanTier,
    *,
    event_id: str | None = None,
) -> None:
    """Handle subscription downgrade to a lower tier.

    - Schedule downgrade for end of billing period
    - Show warning about features that will be lost
    - Send downgrade notification
    - Grace period handling (if cancel_at_period_end is true)
    """
    if await _already_applied(db, event_id, "subscription_downgraded"):
        logger.info("Stripe event %s already applied (subscription_downgraded); skipping", event_id)
        return

    logger.info(
        "Processing subscription downgrade for org %s: %s -> %s",
        org_id,
        old_tier.value,
        new_tier.value,
    )

    cancel_at_period_end = subscription.get("cancel_at_period_end", False)
    current_period_end = None

    if subscription.get("current_period_end"):
        current_period_end = datetime.fromtimestamp(subscription["current_period_end"], tz=UTC)

    # If cancel_at_period_end, keep current tier until period ends
    tier_to_set = old_tier.value if cancel_at_period_end else new_tier.value

    await _update_org(
        db,
        org_id,
        {
            "plan_tier": tier_to_set,
            "subscription_status": subscription.get("status", "active"),
            "stripe_subscription_id": subscription.get("id"),
            "cancel_at_period_end": cancel_at_period_end,
            "current_period_end": current_period_end,
        },
    )

    # Log billing event
    await _log_billing_event(
        db,
        org_id,
        event_type="subscription_downgraded",
        event_data={
            "old_tier": old_tier.value,
            "new_tier": new_tier.value,
            "scheduled": cancel_at_period_end,
            "effective_date": current_period_end.isoformat() if current_period_end else None,
        },
        stripe_event_id=event_id,
    )

    # Get org owner for notification
    user_id, user_email = await _get_org_owner(db, org_id)
    if user_id:
        old_limits = get_plan_limits(old_tier)
        new_limits = get_plan_limits(new_tier)

        message = f"Your subscription will be downgraded to {new_tier.value.title()} plan"
        if cancel_at_period_end and current_period_end:
            message += f' on {current_period_end.strftime("%B %d, %Y")}'
        message += (
            f'. Projects will be limited to {new_limits.max_projects or "unlimited"} '
            f'(currently {old_limits.max_projects or "unlimited"}).'
        )

        await create_notification(
            db,
            payload=CreateNotification(
                user_id=user_id,
                org_id=org_id,
                type=NotificationType.WARNING,
                title="Subscription Downgrade Scheduled",
                message=message,
                data={
                    "old_tier": old_tier.value,
                    "new_tier": new_tier.value,
                    "effective_date": current_period_end.isoformat() if current_period_end else None,
                },
            ),
            recipient_email=user_email,
        )

    logger.info("Subscription downgrade processed for org %s", org_id)


async def handle_payment_failure(
    db: AsyncSession,
    org_id: UUID,
    invoice: dict[str, Any],
    attempt_count: int,
    *,
    event_id: str | None = None,
) -> None:
    """Handle invoice payment failure.

    - Update subscription status to past_due
    - Send payment failure email (1st, 2nd, 3rd attempt)
    - After 3 failures, move to unpaid status
    - Restrict access to free tier modules only after 3 failures
    - Log all payment attempts
    """
    if await _already_applied(db, event_id, "payment_failed"):
        logger.info("Stripe event %s already applied (payment_failed); skipping", event_id)
        return

    logger.warning(
        "Payment failure for org %s: invoice %s (attempt %d)",
        org_id,
        invoice.get("id"),
        attempt_count,
    )

    # Determine status based on attempt count
    if attempt_count >= 3:
        new_status = "unpaid"
        # Move to free tier after 3 failed attempts
        await _update_org(
            db,
            org_id,
            {
                "subscription_status": new_status,
                "plan_tier": PlanTier.FREE.value,
            },
        )
    else:
        new_status = "past_due"
        await _update_org(
            db,
            org_id,
            {
                "subscription_status": new_status,
            },
        )

    # Log billing event
    await _log_billing_event(
        db,
        org_id,
        event_type="payment_failed",
        event_data={
            "invoice_id": invoice.get("id"),
            "attempt_count": attempt_count,
            "amount_due": invoice.get("amount_due"),
            "status": new_status,
        },
        stripe_event_id=event_id,
    )

    # Get org owner for notification
    user_id, user_email = await _get_org_owner(db, org_id)
    if user_id:
        if attempt_count >= 3:
            title = "Payment Failed - Account Downgraded"
            message = (
                "We were unable to process your payment after 3 attempts. "
                "Your account has been downgraded to the Free tier. "
                "Please update your payment method to restore your subscription."
            )
            notif_type = NotificationType.ERROR
        elif attempt_count == 2:
            title = "Payment Failed - Final Attempt"
            message = (
                "We were unable to process your payment (attempt 2 of 3). "
                "Please update your payment method immediately to avoid service interruption."
            )
            notif_type = NotificationType.WARNING
        else:
            title = "Payment Failed"
            message = (
                f"We were unable to process your payment (attempt {attempt_count} of 3). "
                "Please check your payment method."
            )
            notif_type = NotificationType.WARNING

        await create_notification(
            db,
            payload=CreateNotification(
                user_id=user_id,
                org_id=org_id,
                type=notif_type,
                title=title,
                message=message,
                data={
                    "invoice_id": invoice.get("id"),
                    "attempt_count": attempt_count,
                    "amount_due": invoice.get("amount_due"),
                },
            ),
            recipient_email=user_email,
        )

    logger.info("Payment failure processed for org %s (attempt %d)", org_id, attempt_count)


async def handle_subscription_canceled(
    db: AsyncSession,
    org_id: UUID,
    subscription: dict[str, Any],
    *,
    event_id: str | None = None,
) -> None:
    """Handle subscription cancellation.

    - Move org to free tier
    - Preserve data (don't delete anything)
    - Send cancellation confirmation
    - Trigger win-back email sequence after 7 days (via event log)
    """
    if await _already_applied(db, event_id, "subscription_canceled"):
        logger.info("Stripe event %s already applied (subscription_canceled); skipping", event_id)
        return

    logger.info(
        "Processing subscription cancellation for org %s: sub %s",
        org_id,
        subscription.get("id"),
    )

    await _update_org(
        db,
        org_id,
        {
            "plan_tier": PlanTier.FREE.value,
            "subscription_status": "canceled",
            "stripe_subscription_id": subscription.get("id"),
            "cancel_at_period_end": False,
        },
    )

    # Log billing event (will trigger win-back sequence)
    await _log_billing_event(
        db,
        org_id,
        event_type="subscription_canceled",
        event_data={
            "subscription_id": subscription.get("id"),
            "canceled_at": datetime.now(UTC).isoformat(),
        },
        stripe_event_id=event_id,
    )

    # Get org owner for notification
    user_id, user_email = await _get_org_owner(db, org_id)
    if user_id:
        await create_notification(
            db,
            payload=CreateNotification(
                user_id=user_id,
                org_id=org_id,
                type=NotificationType.INFO,
                title="Subscription Canceled",
                message=(
                    "Your subscription has been canceled. Your account has been moved to the Free tier. "
                    "All your data has been preserved and you can resubscribe at any time."
                ),
                data={
                    "subscription_id": subscription.get("id"),
                },
            ),
            recipient_email=user_email,
        )

    logger.info("Subscription cancellation processed for org %s", org_id)


async def handle_trial_will_end(
    db: AsyncSession,
    org_id: UUID,
    subscription: dict[str, Any],
    days_remaining: int,
    *,
    event_id: str | None = None,
) -> None:
    """Handle trial ending soon.

    - Send reminder 3 days before trial ends
    - Send reminder on trial end day
    """
    if await _already_applied(db, event_id, "trial_will_end"):
        logger.info("Stripe event %s already applied (trial_will_end); skipping", event_id)
        return

    logger.info(
        "Trial ending soon for org %s: %d days remaining",
        org_id,
        days_remaining,
    )

    # Get org owner for notification
    user_id, user_email = await _get_org_owner(db, org_id)
    if user_id:
        if days_remaining == 0:
            title = "Trial Ends Today"
            message = "Your trial ends today. Subscribe now to continue using premium features."
        else:
            title = f"Trial Ends in {days_remaining} Days"
            message = f"Your trial ends in {days_remaining} days. Subscribe now to keep your premium features."

        await create_notification(
            db,
            payload=CreateNotification(
                user_id=user_id,
                org_id=org_id,
                type=NotificationType.WARNING,
                title=title,
                message=message,
                data={
                    "days_remaining": days_remaining,
                    "subscription_id": subscription.get("id"),
                },
            ),
            recipient_email=user_email,
        )

    # Log billing event
    await _log_billing_event(
        db,
        org_id,
        event_type="trial_will_end",
        event_data={
            "days_remaining": days_remaining,
            "subscription_id": subscription.get("id"),
        },
        stripe_event_id=event_id,
    )

    logger.info("Trial ending notification sent for org %s", org_id)


async def handle_invoice_paid(
    db: AsyncSession,
    org_id: UUID,
    invoice: dict[str, Any],
    *,
    event_id: str | None = None,
) -> None:
    """Handle successful invoice payment.

    - Ensure subscription is active
    - Clear any past_due status
    - Log successful payment
    """
    if await _already_applied(db, event_id, "invoice_paid"):
        logger.info("Stripe event %s already applied (invoice_paid); skipping", event_id)
        return

    logger.info("Invoice paid for org %s: %s", org_id, invoice.get("id"))

    await _update_org(
        db,
        org_id,
        {
            "subscription_status": "active",
        },
    )

    # Log billing event
    await _log_billing_event(
        db,
        org_id,
        event_type="invoice_paid",
        event_data={
            "invoice_id": invoice.get("id"),
            "amount_paid": invoice.get("amount_paid"),
            "currency": invoice.get("currency"),
        },
        stripe_event_id=event_id,
    )


# ---------------------------------------------------------------------------
# Idempotency helpers
# ---------------------------------------------------------------------------

# org_id of a claim row before its handler has resolved the organization (the
# column is NOT NULL). A row still carrying it after commit is an event whose
# org could not be resolved; its event_type says so ("unresolved").
UNRESOLVED_ORG_ID = UUID("00000000-0000-0000-0000-000000000000")

# BillingEvent is a tenant table (Q-01). A Stripe event's row is keyed by the
# globally unique, signature-verified Stripe event id, and claim_event creates
# it under UNRESOLVED_ORG_ID before the org is known. Finding that row again
# from inside the event's org context therefore has to cross orgs explicitly.
_STRIPE_EVENT_ROW = "stripe webhook: find the event's row by its Stripe event id (claimed before the org is known)"


def _insert_for(db: AsyncSession) -> Any:
    """The dialect's INSERT construct that supports ON CONFLICT."""
    dialect = db.get_bind().dialect.name
    if dialect == "postgresql":
        return postgresql.insert
    if dialect == "sqlite":
        return sqlite.insert
    raise RuntimeError(f"claim_event needs INSERT ... ON CONFLICT; unsupported dialect {dialect!r}")


async def claim_event(
    db: AsyncSession,
    stripe_event_id: str,
    event_type: str,
) -> bool:
    """Atomically claim a Stripe event for processing. True = this caller owns it.

    One statement: ``INSERT ... ON CONFLICT (stripe_event_id) DO NOTHING
    RETURNING id``. There is no window between "is it processed?" and "mark it
    processed" for a concurrent delivery to slip through — the unique index is
    the arbiter. The claim lives in the caller's transaction: commit keeps it,
    rollback (a handler failed) releases it so Stripe's retry can try again.
    """
    insert = _insert_for(db)
    stmt = (
        insert(BillingEvent)
        .values(
            id=uuid.uuid4(),
            org_id=UNRESOLVED_ORG_ID,
            event_type=event_type,
            stripe_event_id=stripe_event_id,
            event_data={"stripe_event_type": event_type, "status": "processing"},
        )
        .on_conflict_do_nothing(index_elements=["stripe_event_id"])
        .returning(BillingEvent.id)
    )
    claimed = (await db.execute(stmt)).scalar_one_or_none()
    return claimed is not None


async def is_event_processed(
    db: AsyncSession,
    stripe_event_id: str,
) -> bool:
    """Whether a Stripe event id has a row in billing_events (read-only check).

    Informational only: deciding whether to process must go through
    ``claim_event``, never through this check followed by a write.
    """
    with tenant_bypass(_STRIPE_EVENT_ROW):
        result = await db.execute(
            select(BillingEvent.id).where(BillingEvent.stripe_event_id == stripe_event_id).limit(1)
        )
    return result.scalar_one_or_none() is not None


async def _already_applied(db: AsyncSession, event_id: str | None, outcome: str) -> bool:
    """True when this Stripe event's row already records ``outcome``."""
    if not event_id:
        return False
    with tenant_bypass(_STRIPE_EVENT_ROW):
        recorded = (
            await db.execute(select(BillingEvent.event_type).where(BillingEvent.stripe_event_id == event_id))
        ).scalar_one_or_none()
    return recorded == outcome


async def get_payment_attempt_count(
    db: AsyncSession,
    org_id: UUID,
    invoice_id: str,
) -> int:
    """The attempt number of the current payment failure for an invoice.

    Counts this org's recorded ``payment_failed`` events for the invoice (one
    row per Stripe event, so retries of one invoice accumulate) and adds one
    for the failure being processed now.
    """
    count = await db.scalar(
        select(func.count())
        .select_from(BillingEvent)
        .where(
            BillingEvent.org_id == org_id,
            BillingEvent.event_type == "payment_failed",
            BillingEvent.event_data["invoice_id"].as_string() == invoice_id,
        )
    )
    return int(count or 0) + 1


# ---------------------------------------------------------------------------
# Database helpers
# ---------------------------------------------------------------------------


async def _update_org(
    db: AsyncSession,
    org_id: UUID,
    data: dict[str, Any],
) -> None:
    """Update columns on the organizations table."""
    if not data:
        return
    assert_known_columns(_OrgModel, data)
    await db.execute(
        update(_OrgModel)
        .where(_OrgModel.id == org_id)
        .values(**data, updated_at=func.now())
        .execution_options(synchronize_session=False)
    )
    await db.flush()


async def _get_org_owner(
    db: AsyncSession,
    org_id: UUID,
) -> tuple[UUID | None, str | None]:
    """Get the owner user_id and email for an organization.

    Returns (user_id, email) or (None, None) if not found. Reads ``users``
    (``org_id`` + ``role``): the ``organization_members`` table the old raw SQL
    joined never existed, so every handler failed on Postgres before it could
    notify anyone.
    """
    row = (
        (
            await db.execute(
                select(User.id, User.email)
                .where(
                    User.org_id == org_id,
                    User.role == UserRole.OWNER,
                    User.deleted_at.is_(None),
                    User.is_active.is_(True),
                )
                .order_by(User.created_at)
                .limit(1)
            )
        )
        .mappings()
        .first()
    )
    if row and row.get("id") and row.get("email"):
        return UUID(str(row["id"])), row["email"]
    return None, None


async def _log_billing_event(
    db: AsyncSession,
    org_id: UUID,
    event_type: str,
    event_data: dict[str, Any],
    stripe_event_id: str | None = None,
) -> None:
    """Record a billing outcome for the audit trail and win-back triggers.

    With a Stripe event id, the outcome is written onto that event's single
    row (the claim row ``claim_event`` created, or a new one when a handler
    is called directly), so one Stripe event is one row however many times it
    is delivered. Without one, a new row is added.
    """
    if stripe_event_id:
        with tenant_bypass(_STRIPE_EVENT_ROW):
            existing = (
                await db.execute(select(BillingEvent).where(BillingEvent.stripe_event_id == stripe_event_id))
            ).scalar_one_or_none()
        if existing is not None:
            existing.org_id = org_id
            existing.event_type = event_type
            existing.event_data = {**event_data, "stripe_event_id": stripe_event_id}
            await db.flush()
            return
    db.add(
        BillingEvent(
            org_id=org_id,
            event_type=event_type,
            event_data={**event_data, "stripe_event_id": stripe_event_id} if stripe_event_id else dict(event_data),
            stripe_event_id=stripe_event_id,
        )
    )
    await db.flush()
