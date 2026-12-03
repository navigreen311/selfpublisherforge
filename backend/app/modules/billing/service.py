"""
Billing service -- handles Stripe customer creation, checkout sessions,
portal sessions, webhook event processing, and usage tracking.
"""

from __future__ import annotations

import logging
from contextlib import nullcontext
from datetime import UTC, datetime
from typing import Any, cast
from uuid import UUID

import stripe
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.exceptions import AppException
from app.core.tenant import tenant_context
from app.modules.billing.plans import (
    PLAN_DEFINITIONS,
    get_plan_limits,
)
from app.modules.billing.schemas import (
    CheckoutRequest,
    CheckoutResponse,
    InvoiceItem,
    InvoiceListResponse,
    PlanInfo,
    PortalRequest,
    PortalResponse,
    SubscriptionResponse,
    UsageStats,
)
from app.schemas.common import PlanTier

logger = logging.getLogger(__name__)
settings = get_settings()

_stripe_configured = False


def _ensure_stripe_configured() -> None:
    """Lazily configure the Stripe API key on first use.

    Raises a clear error when the key is missing or still set to a
    placeholder value, instead of failing cryptically at call time.
    """
    global _stripe_configured
    if _stripe_configured:
        return

    key = settings.STRIPE_SECRET_KEY
    placeholder_patterns = ["PLACEHOLDER", "CHANGE_ME", "YOUR_", "REPLACE_", "TODO", "XXX"]
    if not key or any(p in key.upper() for p in placeholder_patterns):
        raise AppException(
            status_code=500,
            code="STRIPE_NOT_CONFIGURED",
            message="Stripe is not configured. Set STRIPE_SECRET_KEY in environment.",
        )

    stripe.api_key = key
    _stripe_configured = True


# ---------------------------------------------------------------------------
# Mapping: PlanTier -> Stripe Price ID (read from settings)
# ---------------------------------------------------------------------------

_TIER_TO_PRICE_ID: dict[PlanTier, str] = {}


def _resolve_price_ids() -> dict[PlanTier, str]:
    """Lazily resolve Stripe price IDs from settings."""
    global _TIER_TO_PRICE_ID
    if _TIER_TO_PRICE_ID:
        return _TIER_TO_PRICE_ID
    mapping: dict[PlanTier, str] = {}
    if settings.STRIPE_PRICE_STARTER:
        mapping[PlanTier.STARTER] = settings.STRIPE_PRICE_STARTER
    if settings.STRIPE_PRICE_PRO:
        mapping[PlanTier.PRO] = settings.STRIPE_PRICE_PRO
    if settings.STRIPE_PRICE_BUSINESS:
        mapping[PlanTier.BUSINESS] = settings.STRIPE_PRICE_BUSINESS
    if settings.STRIPE_PRICE_ENTERPRISE:
        mapping[PlanTier.ENTERPRISE] = settings.STRIPE_PRICE_ENTERPRISE
    _TIER_TO_PRICE_ID = mapping
    return mapping


def _price_id_for_tier(tier: PlanTier) -> str:
    prices = _resolve_price_ids()
    price_id = prices.get(tier)
    if not price_id:
        raise AppException(
            status_code=400,
            code="INVALID_PLAN",
            message=f"No Stripe price configured for plan tier: {tier.value}",
        )
    return price_id


# ---------------------------------------------------------------------------
# Plan listing
# ---------------------------------------------------------------------------


def list_plans() -> list[PlanInfo]:
    """Return all available plans as PlanInfo objects."""
    plans: list[PlanInfo] = []
    for defn in sorted(PLAN_DEFINITIONS.values(), key=lambda p: p.price_monthly):
        plans.append(
            PlanInfo(
                tier=defn.tier,
                name=defn.name,
                price_monthly=defn.price_monthly,
                description=defn.description,
                max_projects=defn.limits.max_projects,
                ai_generations_per_day=defn.limits.ai_generations_per_day,
                features=defn.limits.features,
                highlight=defn.highlight,
            )
        )
    return plans


# ---------------------------------------------------------------------------
# Subscription retrieval
# ---------------------------------------------------------------------------


async def get_subscription(
    db: AsyncSession,
    org_id: UUID,
) -> SubscriptionResponse:
    """Get the current subscription info for an organization.

    Reads organization data from the DB.  The organization table is expected
    to have columns: plan_tier, subscription_status, stripe_subscription_id,
    stripe_customer_id, current_period_start, current_period_end,
    cancel_at_period_end.
    """
    row = await _get_org_row(db, org_id)
    return SubscriptionResponse(
        org_id=org_id,
        plan_tier=PlanTier(row.get("plan_tier", "free")),
        subscription_status=row.get("subscription_status", "none"),
        stripe_subscription_id=row.get("stripe_subscription_id"),
        stripe_customer_id=row.get("stripe_customer_id"),
        current_period_start=row.get("current_period_start"),
        current_period_end=row.get("current_period_end"),
        cancel_at_period_end=row.get("cancel_at_period_end", False),
    )


# ---------------------------------------------------------------------------
# Stripe Checkout session
# ---------------------------------------------------------------------------


async def create_checkout_session(
    db: AsyncSession,
    org_id: UUID,
    user_email: str,
    request: CheckoutRequest,
) -> CheckoutResponse:
    """Create a Stripe Checkout session for upgrading / subscribing."""
    _ensure_stripe_configured()
    if request.plan_tier == PlanTier.FREE:
        raise AppException(
            status_code=400,
            code="INVALID_PLAN",
            message="Cannot checkout for the Free plan.",
        )

    price_id = _price_id_for_tier(request.plan_tier)
    customer_id = await _ensure_stripe_customer(db, org_id, user_email)

    session = stripe.checkout.Session.create(
        customer=customer_id,
        payment_method_types=["card"],
        mode="subscription",
        line_items=[{"price": price_id, "quantity": 1}],
        success_url=request.success_url,
        cancel_url=request.cancel_url,
        metadata={"org_id": str(org_id), "plan_tier": request.plan_tier.value},
    )

    return CheckoutResponse(checkout_url=session.url, session_id=session.id)


# ---------------------------------------------------------------------------
# Stripe Billing Portal session
# ---------------------------------------------------------------------------


async def create_portal_session(
    db: AsyncSession,
    org_id: UUID,
    request: PortalRequest,
) -> PortalResponse:
    """Create a Stripe Billing Portal session so users can manage payments."""
    _ensure_stripe_configured()
    row = await _get_org_row(db, org_id)
    customer_id = row.get("stripe_customer_id")
    if not customer_id:
        raise AppException(
            status_code=400,
            code="NO_CUSTOMER",
            message="No Stripe customer found. Please subscribe to a plan first.",
        )

    session = stripe.billing_portal.Session.create(
        customer=customer_id,
        return_url=request.return_url,
    )
    return PortalResponse(portal_url=session.url)


# ---------------------------------------------------------------------------
# Usage tracking
# ---------------------------------------------------------------------------


async def get_usage_stats(
    db: AsyncSession,
    org_id: UUID,
) -> UsageStats:
    """Retrieve current usage stats for an organization."""
    from app.modules.billing.usage import (
        AI_GENERATIONS_BASIS,
        PROJECTS_BASIS,
        count_ai_generations_today,
        count_projects,
    )

    row = await _get_org_row(db, org_id)
    tier = PlanTier(row.get("plan_tier", "free"))
    limits = get_plan_limits(tier)

    return UsageStats(
        org_id=org_id,
        plan_tier=tier,
        projects_used=await count_projects(db, org_id),
        projects_limit=limits.max_projects,
        ai_generations_used_today=await count_ai_generations_today(db, org_id),
        ai_generations_daily_limit=limits.ai_generations_per_day,
        current_period_start=row.get("current_period_start"),
        current_period_end=row.get("current_period_end"),
        basis={"projects_used": PROJECTS_BASIS, "ai_generations_used_today": AI_GENERATIONS_BASIS},
    )


# ---------------------------------------------------------------------------
# Invoices
# ---------------------------------------------------------------------------


async def list_invoices(
    db: AsyncSession,
    org_id: UUID,
    limit: int = 10,
) -> InvoiceListResponse:
    """Fetch invoices for the organization from Stripe."""
    _ensure_stripe_configured()
    row = await _get_org_row(db, org_id)
    customer_id = row.get("stripe_customer_id")
    if not customer_id:
        return InvoiceListResponse(invoices=[], has_more=False)

    result = stripe.Invoice.list(customer=customer_id, limit=limit)
    invoices: list[InvoiceItem] = []
    for inv in result.data:
        invoices.append(
            InvoiceItem(
                id=inv.id,
                number=inv.number,
                status=inv.status or "unknown",
                amount_due=inv.amount_due,
                amount_paid=inv.amount_paid,
                currency=inv.currency or "usd",
                created=datetime.fromtimestamp(inv.created, tz=UTC),
                period_start=datetime.fromtimestamp(inv.period_start, tz=UTC),
                period_end=datetime.fromtimestamp(inv.period_end, tz=UTC),
                hosted_invoice_url=inv.hosted_invoice_url,
                invoice_pdf=inv.invoice_pdf,
            )
        )
    return InvoiceListResponse(invoices=invoices, has_more=result.has_more)


# ---------------------------------------------------------------------------
# Webhook handling
# ---------------------------------------------------------------------------

HANDLED_EVENTS = {
    "customer.subscription.created",
    "customer.subscription.updated",
    "customer.subscription.deleted",
    "customer.subscription.trial_will_end",
    "invoice.paid",
    "invoice.payment_failed",
}


async def handle_webhook_event(
    db: AsyncSession,
    payload: bytes,
    sig_header: str,
) -> dict[str, str]:
    """Verify and process a Stripe webhook event with idempotency.

    Returns a dict with at minimum ``{"status": "..."}`` indicating
    the processing result.

    Features:
    - Signature verification
    - Idempotency via event ID tracking
    - Upgrade/downgrade detection
    - Payment failure retry tracking
    - Trial ending notifications
    """
    _ensure_stripe_configured()
    try:
        event = stripe.Webhook.construct_event(payload, sig_header, settings.STRIPE_WEBHOOK_SECRET)
    except stripe.SignatureVerificationError:
        raise AppException(
            status_code=400,
            code="WEBHOOK_SIGNATURE_INVALID",
            message="Invalid Stripe webhook signature.",
        ) from None

    event_id: str = event["id"]
    event_type: str = event["type"]
    logger.info("Received Stripe webhook event: %s (id: %s)", event_type, event_id)

    if event_type not in HANDLED_EVENTS:
        return {"status": "ignored", "event_type": event_type}

    from app.modules.billing.webhook_handlers import claim_event

    # Atomic claim (insert-on-conflict on the unique event id): exactly one
    # delivery of an event processes it, however many arrive at once. The
    # old is_event_processed()-then-mark_event_processed() pair let two
    # concurrent deliveries both pass the check and both apply the event.
    if not await claim_event(db, event_id, event_type):
        logger.info("Event %s already processed or in progress, skipping", event_id)
        return {"status": "duplicate", "event_type": event_type, "event_id": event_id}

    data_object: dict[str, Any] = event["data"]["object"]

    # A webhook request has no signed-in user, so no tenant context. Act as
    # the event's organization (when it resolves) so tenant-scoped reads the
    # handlers make — notifications, preferences — are scoped to it.
    org_hint = await _resolve_event_org(db, event_type, data_object)
    with tenant_context(org_hint) if org_hint else nullcontext():
        if event_type.startswith("customer.subscription."):
            await _handle_subscription_event(db, event_type, data_object, event_id)
        elif event_type == "invoice.paid":
            await _handle_invoice_paid(db, data_object, event_id)
        elif event_type == "invoice.payment_failed":
            await _handle_invoice_payment_failed(db, data_object, event_id)

    await db.commit()

    return {"status": "processed", "event_type": event_type, "event_id": event_id}


# ---------------------------------------------------------------------------
# Internal webhook handlers
# ---------------------------------------------------------------------------


async def _resolve_event_org(db: AsyncSession, event_type: str, obj: dict[str, Any]) -> UUID | None:
    """The organization a Stripe object belongs to, or None.

    Subscriptions carry ``metadata.org_id`` (set at checkout); anything else
    resolves through the Stripe customer id stored on the organization.
    """
    if event_type.startswith("customer.subscription."):
        raw = (obj.get("metadata") or {}).get("org_id")
        if raw:
            try:
                return UUID(str(raw))
            except ValueError:
                logger.warning("Stripe %s carries a malformed metadata.org_id", event_type)
    found = await _org_id_from_customer(db, obj.get("customer"))
    return UUID(found) if found else None


async def _handle_subscription_event(
    db: AsyncSession,
    event_type: str,
    subscription: dict[str, Any],
    event_id: str,
) -> None:
    """Process subscription created / updated / deleted events with upgrade/downgrade detection."""
    from app.modules.billing.plans import is_upgrade
    from app.modules.billing.webhook_handlers import (
        UNRESOLVED_ORG_ID,
        _log_billing_event,
        handle_subscription_canceled,
        handle_subscription_downgrade,
        handle_subscription_upgrade,
        handle_trial_will_end,
    )

    # Resolve org_id
    org_id_str = subscription.get("metadata", {}).get("org_id")
    if not org_id_str:
        # Try to resolve from customer
        customer_id = subscription.get("customer")
        org_id_str = await _org_id_from_customer(db, customer_id)

    if not org_id_str:
        logger.warning("No org_id found for subscription event %s", event_type)
        await _log_billing_event(
            db,
            UNRESOLVED_ORG_ID,
            "unresolved",
            {"stripe_event_type": event_type, "subscription_id": subscription.get("id")},
            stripe_event_id=event_id,
        )
        return

    org_id = UUID(org_id_str) if isinstance(org_id_str, str) else org_id_str

    # Special handling for specific events
    if event_type == "customer.subscription.deleted":
        await handle_subscription_canceled(db, org_id, subscription, event_id=event_id)
        return

    if event_type == "customer.subscription.trial_will_end":
        # Calculate days remaining
        trial_end = subscription.get("trial_end")
        if trial_end:
            days_remaining = max(0, int((trial_end - datetime.now(UTC).timestamp()) / 86400))
            await handle_trial_will_end(db, org_id, subscription, days_remaining, event_id=event_id)
        return

    # For created/updated events, detect upgrade/downgrade
    plan_tier_value = subscription.get("metadata", {}).get("plan_tier")
    if not plan_tier_value:
        # If no plan tier in metadata, fall back to basic update
        logger.warning("No plan_tier in subscription metadata for event %s", event_type)
        status = subscription.get("status", "active")
        cancel_at_period_end = subscription.get("cancel_at_period_end", False)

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
                "subscription_status": status,
                "stripe_subscription_id": subscription.get("id"),
                "cancel_at_period_end": cancel_at_period_end,
                "current_period_start": current_period_start,
                "current_period_end": current_period_end,
            },
        )
        await _log_billing_event(
            db,
            org_id,
            "subscription_updated",
            {"subscription_id": subscription.get("id"), "status": status, "plan_tier": None},
            stripe_event_id=event_id,
        )
        return

    new_tier = PlanTier(plan_tier_value)

    # Get current tier
    org_row = await _get_org_row(db, org_id)
    old_tier = PlanTier(org_row.get("plan_tier", "free"))

    # Detect upgrade vs downgrade
    if old_tier != new_tier:
        if is_upgrade(old_tier, new_tier):
            await handle_subscription_upgrade(db, org_id, subscription, old_tier, new_tier, event_id=event_id)
        else:
            await handle_subscription_downgrade(db, org_id, subscription, old_tier, new_tier, event_id=event_id)
    else:
        # Same tier, just update subscription data
        status = subscription.get("status", "active")
        cancel_at_period_end = subscription.get("cancel_at_period_end", False)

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
                "subscription_status": status,
                "stripe_subscription_id": subscription.get("id"),
                "cancel_at_period_end": cancel_at_period_end,
                "current_period_start": current_period_start,
                "current_period_end": current_period_end,
            },
        )
        await _log_billing_event(
            db,
            org_id,
            "subscription_updated",
            {"subscription_id": subscription.get("id"), "status": status, "plan_tier": new_tier.value},
            stripe_event_id=event_id,
        )

    logger.info(
        "Processed %s for org %s: %s -> %s",
        event_type,
        org_id,
        old_tier.value,
        new_tier.value,
    )


async def _handle_invoice_paid(
    db: AsyncSession,
    invoice: dict[str, Any],
    event_id: str,
) -> None:
    """Handle a successful invoice payment."""
    from app.modules.billing.webhook_handlers import handle_invoice_paid

    customer_id = invoice.get("customer")
    org_id_str = await _org_id_from_customer(db, customer_id)
    if org_id_str:
        org_id = UUID(org_id_str)
        await handle_invoice_paid(db, org_id, invoice, event_id=event_id)
    else:
        await _record_unresolved(db, "invoice.paid", invoice, event_id)


async def _handle_invoice_payment_failed(
    db: AsyncSession,
    invoice: dict[str, Any],
    event_id: str,
) -> None:
    """Handle a failed invoice payment with retry tracking."""
    from app.modules.billing.webhook_handlers import (
        get_payment_attempt_count,
        handle_payment_failure,
    )

    customer_id = invoice.get("customer")
    org_id_str = await _org_id_from_customer(db, customer_id)
    if org_id_str:
        org_id = UUID(org_id_str)
        invoice_id = invoice.get("id")

        # Get attempt count for this invoice
        attempt_count = await get_payment_attempt_count(db, org_id, str(invoice_id))

        await handle_payment_failure(db, org_id, invoice, attempt_count, event_id=event_id)
    else:
        await _record_unresolved(db, "invoice.payment_failed", invoice, event_id)


async def _record_unresolved(db: AsyncSession, event_type: str, obj: dict[str, Any], event_id: str) -> None:
    """Mark a claimed event whose organization could not be resolved."""
    from app.modules.billing.webhook_handlers import UNRESOLVED_ORG_ID, _log_billing_event

    logger.warning("No organization for Stripe %s %s (customer %s)", event_type, event_id, obj.get("customer"))
    await _log_billing_event(
        db,
        UNRESOLVED_ORG_ID,
        "unresolved",
        {"stripe_event_type": event_type, "object_id": obj.get("id"), "customer": obj.get("customer")},
        stripe_event_id=event_id,
    )


# ---------------------------------------------------------------------------
# Stripe customer helpers
# ---------------------------------------------------------------------------


async def _ensure_stripe_customer(
    db: AsyncSession,
    org_id: UUID,
    email: str,
) -> str:
    """Return the Stripe customer ID for an org, creating one if needed."""
    _ensure_stripe_configured()
    row = await _get_org_row(db, org_id)
    existing_customer_id = row.get("stripe_customer_id")
    if existing_customer_id:
        return cast("str", existing_customer_id)

    customer = stripe.Customer.create(
        email=email,
        metadata={"org_id": str(org_id)},
    )
    await _update_org(db, org_id, {"stripe_customer_id": customer.id})
    return customer.id


# ---------------------------------------------------------------------------
# Database helpers (raw SQL to avoid depending on an ORM model from W02)
# ---------------------------------------------------------------------------


async def _get_org_row(db: AsyncSession, org_id: UUID) -> dict[str, Any]:
    """Fetch the organization row as a dict of its columns.

    A Core select on the organizations table (not the ORM entity, whose
    relationships reach tenant tables), so the id is bound with the column's
    own type: the raw ``WHERE id = :org_id`` string compare this replaced
    matched nothing on a backend that stores UUIDs in another format.
    """
    from app.models.organization import Organization

    table = Organization.__table__
    row = await db.execute(select(table).where(table.c.id == org_id, table.c.deleted_at.is_(None)).limit(1))
    result = row.mappings().first()
    if not result:
        raise AppException(
            status_code=404,
            code="ORG_NOT_FOUND",
            message=f"Organization {org_id} not found.",
        )
    out = dict(result)
    for key in ("plan_tier", "subscription_status"):
        value = out.get(key)
        if value is not None and hasattr(value, "value"):
            out[key] = value.value
    return out


async def _update_org(
    db: AsyncSession,
    org_id: UUID,
    data: dict[str, Any],
) -> None:
    """Update columns on the organizations table (validated column names)."""
    from app.modules.billing.webhook_handlers import _update_org as _orm_update_org

    await _orm_update_org(db, org_id, data)


async def _org_id_from_customer(
    db: AsyncSession,
    customer_id: str | None,
) -> str | None:
    """Resolve an org_id from a Stripe customer ID."""
    if not customer_id:
        return None
    from app.models.organization import Organization

    table = Organization.__table__
    row = await db.execute(
        select(table.c.id).where(table.c.stripe_customer_id == customer_id, table.c.deleted_at.is_(None)).limit(1)
    )
    result = row.mappings().first()
    return str(result["id"]) if result else None
