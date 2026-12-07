"""Admin service -- platform administration and user management."""

from __future__ import annotations

import inspect
import logging
from datetime import UTC, datetime
from typing import Any
from uuid import UUID

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.tenant import tenant_bypass, tenant_context
from app.models.organization import Organization
from app.models.platform import PlatformAuditLog
from app.models.project import Book, Project
from app.models.user import User, UserRole
from app.modules.admin.schemas import (
    ActivityLogEntry,
    ActivityLogFilters,
    ActivityLogResponse,
    AdminOrgDetail,
    AdminUserDetail,
    BillingOverview,
    FeatureFlag,
    FeatureFlagsResponse,
    InviteUserRequest,
    PlatformStatsResponse,
    UpdateOrgRequest,
    UpdateUserRequest,
    UserListItem,
    UserListRequest,
    UserListResponse,
)
from app.modules.agent_system.models import AgentTask
from app.modules.billing import feature_flags as flags
from app.modules.billing.models import Invoice
from app.modules.billing.plans import PLAN_DEFINITIONS, get_plan_limits
from app.modules.billing.usage import (
    AI_GENERATIONS_BASIS,
    PROJECTS_BASIS,
    count_ai_generations_today,
    count_ai_tokens_since,
    count_projects,
)
from app.schemas.common import PlanTier

# Every function here serves the platform-admin panel (the router requires
# ``require_platform_admin``) and reads across organizations, so reads of
# tenant tables run inside ``tenant_bypass`` with a reason, and per-org counts
# inside ``tenant_context(<that org>)``.

logger = logging.getLogger(__name__)


async def list_users(
    db: AsyncSession,
    request: UserListRequest,
) -> UserListResponse:
    """List all users with optional filtering.

    Args:
        db: Database session
        request: Filter and pagination parameters

    Returns:
        UserListResponse containing users and total count
    """
    query = select(User)

    if request.search:
        search_term = f"%{request.search}%"
        query = query.where((User.email.ilike(search_term)) | (User.name.ilike(search_term)))

    if request.tier:
        # Join with organization to filter by tier
        query = query.join(Organization).where(Organization.plan_tier == request.tier)

    # Get total count (users is not a tenant table; the per-user org lookups
    # below load Organization, whose relationships reach tenant tables).
    count_query = select(func.count()).select_from(query.subquery())
    total = await db.scalar(count_query) or 0

    # Apply pagination
    query = query.limit(request.limit).offset(request.offset).order_by(User.created_at.desc())

    result = await db.execute(query)
    users = result.scalars().all()

    # Build response
    user_items = []
    for user in users:
        # Get user's organization to determine tier
        org_query = select(Organization).where(Organization.id == user.org_id)
        with tenant_bypass("platform admin: user list reads every user's organization"):
            org_result = await db.execute(org_query)
        org = org_result.scalar_one_or_none()

        user_items.append(
            UserListItem(
                id=user.id,
                email=user.email,
                name=user.name,
                created_at=user.created_at,
                tier=org.plan_tier if org else PlanTier.FREE,
                is_active=user.is_active,
            )
        )

    return UserListResponse(users=user_items, total=total)


def _flag_out(state: flags.FlagState) -> FeatureFlag:
    return FeatureFlag(
        key=state.key,
        enabled=state.enabled,
        description=state.description,
        overrides={str(org): on for org, on in state.overrides.items()},
        persisted=state.persisted,
    )


async def get_feature_flags(db: AsyncSession) -> FeatureFlagsResponse:
    """Every flag (persisted, plus code-known flags not yet written) with its per-org overrides."""
    return FeatureFlagsResponse(flags=[_flag_out(s) for s in await flags.list_flags(db)])


async def create_feature_flag(
    db: AsyncSession,
    flag_key: str,
    enabled: bool,
    description: str | None = None,
    actor_id: UUID | None = None,
) -> FeatureFlag:
    """Create a new flag (409 if the key exists)."""
    return _flag_out(await flags.create_flag(db, flag_key, enabled=enabled, description=description, actor_id=actor_id))


async def update_feature_flag(
    db: AsyncSession,
    flag_key: str,
    enabled: bool,
    description: str | None = None,
    actor_id: UUID | None = None,
) -> FeatureFlag:
    """Set a flag's global value (404 for a key that is neither persisted nor known)."""
    return _flag_out(await flags.update_flag(db, flag_key, enabled=enabled, description=description, actor_id=actor_id))


async def delete_feature_flag(db: AsyncSession, flag_key: str) -> None:
    await flags.delete_flag(db, flag_key)


async def _require_org(db: AsyncSession, org_id: UUID) -> None:
    exists = await db.scalar(
        select(Organization.id).where(Organization.id == org_id, Organization.deleted_at.is_(None))
    )
    if exists is None:
        raise AppException(status_code=404, code="ORG_NOT_FOUND", message="Organization not found")


async def set_feature_flag_override(
    db: AsyncSession, flag_key: str, org_id: UUID, enabled: bool, actor_id: UUID | None = None
) -> FeatureFlag:
    await _require_org(db, org_id)
    return _flag_out(await flags.set_override(db, flag_key, org_id, enabled=enabled, actor_id=actor_id))


async def clear_feature_flag_override(db: AsyncSession, flag_key: str, org_id: UUID) -> FeatureFlag:
    return _flag_out(await flags.clear_override(db, flag_key, org_id))


async def deactivate_user(db: AsyncSession, user_id: UUID) -> dict:
    """Deactivate a user account.

    Args:
        db: Database session
        user_id: User ID to deactivate

    Returns:
        Success message dict

    Raises:
        AppException: If user not found
    """
    query = select(User).where(User.id == user_id)
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    if not user:
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found")

    user.is_active = False
    await db.commit()
    logger.info(f"Deactivated user {user_id}")

    return {"message": f"User {user_id} deactivated successfully"}


# ---------------------------------------------------------------------------
# Platform Statistics
# ---------------------------------------------------------------------------


def _month_start(now: datetime | None = None) -> datetime:
    current = now or datetime.now(UTC)
    return current.replace(day=1, hour=0, minute=0, second=0, microsecond=0)


async def get_platform_stats(db: AsyncSession) -> PlatformStatsResponse:
    """Platform-wide statistics.

    ``ai_tasks_month`` / ``tokens_month`` count agent tasks that used LLM
    tokens this calendar month (UTC); ``monthly_revenue`` is the list price
    of every organization whose subscription is active or trialing on a paid
    plan (MRR at list price; Stripe discounts are not visible here).
    ``storage_used_bytes`` stays 0: nothing tracks storage per object yet.
    """
    users_total = await db.scalar(select(func.count()).select_from(User)) or 0
    users_active_week = await db.scalar(select(func.count()).select_from(User).where(User.is_active.is_(True))) or 0
    organizations = await db.scalar(select(func.count()).select_from(Organization)) or 0
    books = await db.scalar(select(func.count()).select_from(Book)) or 0

    since = _month_start()
    # agent_tasks is a tenant table (Q-01); these are platform-wide totals.
    with tenant_bypass("platform admin: platform-wide agent task totals"):
        ai_tasks_month = (
            await db.scalar(
                select(func.count())
                .select_from(AgentTask)
                .where(AgentTask.created_at >= since, AgentTask.tokens_used > 0, AgentTask.deleted_at.is_(None))
            )
            or 0
        )
        tokens_month = (
            await db.scalar(
                select(func.coalesce(func.sum(AgentTask.tokens_used), 0)).where(
                    AgentTask.created_at >= since, AgentTask.deleted_at.is_(None)
                )
            )
            or 0
        )

    tier_rows = (
        await db.execute(
            select(Organization.plan_tier, func.count())
            .where(
                Organization.deleted_at.is_(None),
                Organization.subscription_status.in_(["active", "trialing"]),
            )
            .group_by(Organization.plan_tier)
        )
    ).all()
    cents = 0
    for tier, n in tier_rows:
        definition = PLAN_DEFINITIONS.get(PlanTier(getattr(tier, "value", tier)))
        if definition is not None:
            cents += definition.price_monthly * int(n)

    return PlatformStatsResponse(
        users_total=users_total,
        users_active_week=users_active_week,
        organizations=organizations,
        books=books,
        ai_tasks_month=int(ai_tasks_month),
        tokens_month=int(tokens_month),
        storage_used_bytes=0,
        monthly_revenue=cents / 100.0,
    )


# ---------------------------------------------------------------------------
# Activity Log
# ---------------------------------------------------------------------------


async def get_activity_log(
    db: AsyncSession,
    filters: ActivityLogFilters,
) -> ActivityLogResponse:
    """Read the platform audit log (``platform_audit_log``, read only), newest first.

    Filters: ``action`` (exact, or a prefix when it ends with ``.`` or ``*``,
    e.g. ``auth.``), ``resource_type`` (the row's ``target_type``),
    ``org_id``, ``actor_user_id``, ``from_date``/``to_date`` (inclusive), and
    ``limit``/``offset``. Actor names come from ``users`` (a deleted actor
    shows as "Unknown").
    """
    conditions: list[Any] = []
    if filters.action:
        action = filters.action
        if action.endswith(("*", ".")):
            prefix = action.rstrip("*")
            escaped = prefix.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
            conditions.append(PlatformAuditLog.action.like(f"{escaped}%", escape="\\"))
        else:
            conditions.append(PlatformAuditLog.action == action)
    if filters.resource_type:
        conditions.append(PlatformAuditLog.target_type == filters.resource_type)
    if filters.org_id:
        conditions.append(PlatformAuditLog.org_id == filters.org_id)
    if filters.actor_user_id:
        conditions.append(PlatformAuditLog.actor_user_id == filters.actor_user_id)
    if filters.from_date:
        conditions.append(PlatformAuditLog.created_at >= filters.from_date)
    if filters.to_date:
        conditions.append(PlatformAuditLog.created_at <= filters.to_date)

    total = await db.scalar(select(func.count()).select_from(PlatformAuditLog).where(*conditions)) or 0
    rows = (
        await db.execute(
            select(PlatformAuditLog, User.name, User.email)
            .outerjoin(User, User.id == PlatformAuditLog.actor_user_id)
            .where(*conditions)
            .order_by(PlatformAuditLog.seq.desc())
            .limit(filters.limit)
            .offset(filters.offset)
        )
    ).all()

    activities = [
        ActivityLogEntry(
            id=row.id,
            user_id=row.actor_user_id,
            user_name=name or ("System" if row.actor_user_id is None else "Unknown"),
            user_email=email or "",
            org_id=row.org_id,
            action=row.action,
            resource_type=row.target_type,
            resource_id=row.target_id,
            details=row.metadata_ or None,
            ip_address=row.ip,
            created_at=row.created_at,
        )
        for row, name, email in rows
    ]
    return ActivityLogResponse(activities=activities, total=int(total))


# ---------------------------------------------------------------------------
# User Management
# ---------------------------------------------------------------------------


async def get_user_detail(db: AsyncSession, user_id: UUID) -> AdminUserDetail:
    """Detailed user information.

    ``books_count`` / ``manuscripts_count`` are the user's organization's
    books and their manuscripts (books belong to org projects, not to a
    user); ``ai_tasks_count`` is agent tasks the user created.
    """
    from app.models.content import Manuscript

    query = select(User).where(User.id == user_id)
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    if not user:
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found")

    org_name = await db.scalar(select(Organization.name).where(Organization.id == user.org_id))

    with tenant_context(user.org_id):
        books_count = (
            await db.scalar(
                select(func.count())
                .select_from(Book)
                .join(Project, Project.id == Book.project_id)
                .where(Project.org_id == user.org_id, Book.deleted_at.is_(None))
            )
            or 0
        )
        manuscripts_count = (
            await db.scalar(
                select(func.count())
                .select_from(Manuscript)
                .join(Book, Book.id == Manuscript.book_id)
                .join(Project, Project.id == Book.project_id)
                .where(Project.org_id == user.org_id)
            )
            or 0
        )
    ai_tasks_count = (
        await db.scalar(
            select(func.count())
            .select_from(AgentTask)
            .where(AgentTask.created_by == user.id, AgentTask.deleted_at.is_(None))
        )
        or 0
    )
    last_active = await db.scalar(
        select(func.max(PlatformAuditLog.created_at)).where(PlatformAuditLog.actor_user_id == user.id)
    )

    return AdminUserDetail(
        id=user.id,
        email=user.email,
        name=user.name,
        role=user.role.value if hasattr(user.role, "value") else str(user.role),
        status="active" if user.is_active else "inactive",
        org_id=user.org_id,
        org_name=org_name or "Unknown",
        last_active=last_active,
        books_count=int(books_count),
        manuscripts_count=int(manuscripts_count),
        ai_tasks_count=int(ai_tasks_count),
        permissions=[],
    )


_INVITE_ROLES = {r.value for r in UserRole}


async def invite_user(
    db: AsyncSession,
    org_id: UUID,
    data: InviteUserRequest,
    actor: dict[str, Any],
) -> dict:
    """Invite someone to an organization through the team invitation flow.

    Calls ``organization.service.create_invitation(db, org_id, email, role,
    actor)`` — P-04's real flow: a persisted invitation with a hashed token,
    an email, and an audit row. Until that flow is on main the function there
    is a placeholder with no ``actor`` parameter that stores nothing; calling
    it would report an invitation that does not exist, so this refuses with
    503 instead.
    """
    from app.modules.organization import service as org_service

    org_name = await db.scalar(
        select(Organization.name).where(Organization.id == org_id, Organization.deleted_at.is_(None))
    )
    if org_name is None:
        raise AppException(status_code=404, code="ORG_NOT_FOUND", message="Organization not found")

    role = data.role.lower()
    if role not in _INVITE_ROLES or role == UserRole.OWNER.value:
        raise AppException(
            status_code=422,
            code="INVALID_ROLE",
            message=f"Role must be one of: {', '.join(sorted(_INVITE_ROLES - {UserRole.OWNER.value}))}",
        )

    create = getattr(org_service, "create_invitation", None)
    if create is None or "actor" not in inspect.signature(create).parameters:
        raise AppException(
            status_code=503,
            code="INVITATIONS_UNAVAILABLE",
            message="Team invitations are not available yet (the invitation flow has not shipped).",
        )

    # The invitation belongs to the target org; act in its tenant context.
    # The platform admin acts with owner authority over it.
    acting = {**actor, "org_id": org_id, "role": UserRole.OWNER.value}
    with tenant_context(org_id):
        invitation = await create(db, org_id, data.email, role, acting)
    logger.info("Platform admin %s invited a user to org %s as %s", actor.get("user_id"), org_id, role)
    invitation_id = getattr(invitation, "id", None)
    return {"message": f"Invitation sent to {data.email}", "invitation_id": invitation_id}


async def update_user(
    db: AsyncSession,
    user_id: UUID,
    data: UpdateUserRequest,
) -> dict:
    """Update a user's role and/or status."""
    query = select(User).where(User.id == user_id)
    result = await db.execute(query)
    user = result.scalar_one_or_none()

    if not user:
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found")

    if data.role is not None:
        try:
            user.role = UserRole(data.role)
        except ValueError:
            raise AppException(
                status_code=422,
                code="INVALID_ROLE",
                message=f"Role must be one of: {', '.join(sorted(_INVITE_ROLES))}",
            ) from None
    if data.status is not None:
        user.is_active = data.status == "active"

    await db.commit()
    await db.refresh(user)

    logger.info(f"Updated user {user_id}")

    return {"message": f"User {user_id} updated successfully"}


async def reset_user_password(db: AsyncSession, user_id: UUID) -> dict:
    """Start a password reset for a user: the same flow as /auth/forgot-password.

    ``auth.service.forgot_password`` stores a hashed, 1-hour reset token on
    the user; the raw token goes only into the reset link emailed to the
    user's address (never into the response or the logs).
    """
    from app.config import get_settings
    from app.modules.auth.service import forgot_password
    from app.modules.notifications.email import send_transactional_email

    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if not user:
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found")
    if not user.is_active or user.deleted_at is not None:
        raise AppException(
            status_code=409, code="USER_INACTIVE", message="Cannot reset the password of an inactive user"
        )

    raw_token = await forgot_password(db, email=user.email)
    if raw_token is None:  # pragma: no cover - the user was just read by id
        raise AppException(status_code=404, code="USER_NOT_FOUND", message="User not found")
    reset_url = f"{get_settings().FRONTEND_URL}/reset-password?token={raw_token}"
    send_transactional_email(
        to_email=user.email,
        template_name="password_reset",
        context={"name": user.name or "User", "reset_url": reset_url},
    )
    logger.info("Password reset initiated for user %s by a platform admin", user_id)
    return {"message": f"Password reset email sent to {user.email}"}


# ---------------------------------------------------------------------------
# Organization Management
# ---------------------------------------------------------------------------


def _tier_value(org: Organization) -> str:
    tier = org.plan_tier
    return str(getattr(tier, "value", tier) or PlanTier.FREE.value)


async def _org_detail(db: AsyncSession, org: Organization) -> AdminOrgDetail:
    member_count = await db.scalar(select(func.count()).select_from(User).where(User.org_id == org.id)) or 0
    owner = (
        await db.execute(
            select(User.name)
            .where(User.org_id == org.id, User.role.in_([UserRole.OWNER, UserRole.ADMIN]))
            .order_by(User.role.desc(), User.created_at)
            .limit(1)
        )
    ).scalar_one_or_none()
    with tenant_context(org.id):
        books_count = (
            await db.scalar(
                select(func.count())
                .select_from(Book)
                .join(Project, Project.id == Book.project_id)
                .where(Project.org_id == org.id, Book.deleted_at.is_(None))
            )
            or 0
        )
    toggles = {s.key: s.overrides[org.id] for s in await flags.list_flags(db) if org.id in s.overrides}
    return AdminOrgDetail(
        id=org.id,
        name=org.name,
        slug=org.slug,
        plan_tier=_tier_value(org),
        subscription_status=str(getattr(org.subscription_status, "value", org.subscription_status) or ""),
        owner_name=owner or "Unknown",
        member_count=int(member_count),
        books_count=int(books_count),
        projects_count=await count_projects(db, org.id),
        storage_used_bytes=0,
        storage_limit_bytes=1073741824,  # 1GB default; storage is not tracked per object yet
        feature_toggles=toggles,
        created_at=org.created_at,
    )


async def _load_orgs(db: AsyncSession, org_id: UUID | None = None) -> list[Organization]:
    query = select(Organization).order_by(Organization.created_at.desc())
    if org_id is not None:
        query = query.where(Organization.id == org_id)
    # Loading Organization pulls its relationships (projects, series, ...),
    # which are tenant tables: an admin view must see every org's.
    with tenant_bypass("platform admin: organization list/detail across organizations"):
        return list((await db.execute(query)).scalars().all())


async def get_organizations(db: AsyncSession) -> list[AdminOrgDetail]:
    """Every organization with its plan, members, books and flag overrides."""
    return [await _org_detail(db, org) for org in await _load_orgs(db)]


async def get_org_detail(db: AsyncSession, org_id: UUID) -> AdminOrgDetail:
    """One organization's details (404 if it does not exist)."""
    orgs = await _load_orgs(db, org_id)
    if not orgs:
        raise AppException(status_code=404, code="ORG_NOT_FOUND", message="Organization not found")
    return await _org_detail(db, orgs[0])


async def update_org(
    db: AsyncSession,
    org_id: UUID,
    data: UpdateOrgRequest,
    actor_id: UUID | None = None,
) -> dict:
    """Rename an organization and/or set its feature-flag overrides.

    ``feature_toggles`` maps flag key -> bool (an override) or null (clear
    the override).
    """
    orgs = await _load_orgs(db, org_id)
    if not orgs:
        raise AppException(status_code=404, code="ORG_NOT_FOUND", message="Organization not found")
    org = orgs[0]

    if data.name is not None:
        org.name = data.name
    for key, value in (data.feature_toggles or {}).items():
        if value is None:
            try:
                await flags.clear_override(db, key, org_id)
            except AppException as exc:
                if exc.status_code != 404:
                    raise
        else:
            await flags.set_override(db, key, org_id, enabled=bool(value), actor_id=actor_id)

    await db.commit()

    logger.info(f"Updated organization {org_id}")

    return {"message": f"Organization {org_id} updated successfully"}


# ---------------------------------------------------------------------------
# Billing
# ---------------------------------------------------------------------------


async def _org_billing_row(db: AsyncSession, org_id: UUID) -> Any:
    row = (
        await db.execute(
            select(
                Organization.plan_tier,
                Organization.subscription_status,
                Organization.stripe_customer_id,
                Organization.stripe_subscription_id,
                Organization.current_period_start,
                Organization.current_period_end,
                Organization.cancel_at_period_end,
            ).where(Organization.id == org_id, Organization.deleted_at.is_(None))
        )
    ).first()
    if row is None:
        raise AppException(status_code=404, code="ORG_NOT_FOUND", message="Organization not found")
    return row


async def _usage(db: AsyncSession, org_id: UUID, tier: PlanTier) -> dict[str, Any]:
    limits = get_plan_limits(tier)
    projects = await count_projects(db, org_id)
    generations = await count_ai_generations_today(db, org_id)

    def meter(used: int, limit: int | None, basis: str) -> dict[str, Any]:
        pct = round(100.0 * used / limit, 1) if limit else None
        return {"used": used, "limit": limit, "percentage": pct, "basis": basis}

    return {
        "projects": meter(projects, limits.max_projects, PROJECTS_BASIS),
        "ai_generations_today": meter(generations, limits.ai_generations_per_day, AI_GENERATIONS_BASIS),
        "ai_tokens_month": {
            "used": await count_ai_tokens_since(db, org_id, _month_start()),
            "limit": None,
            "percentage": None,
            "basis": "LLM tokens used by agent tasks this calendar month (UTC)",
        },
    }


async def list_org_invoices(db: AsyncSession, org_id: UUID, limit: int = 24) -> list[dict[str, Any]]:
    """Invoices recorded for the org in the ``invoices`` table, newest first."""
    # invoices is a tenant table (Q-01); a platform admin reads another org's.
    with tenant_context(org_id):
        rows = (
            (
                await db.execute(
                    select(Invoice).where(Invoice.org_id == org_id).order_by(Invoice.created_at.desc()).limit(limit)
                )
            )
            .scalars()
            .all()
        )
    return [
        {
            "id": str(inv.id),
            "amount": float(inv.amount),
            "currency": inv.currency,
            "description": inv.description,
            "status": inv.status,
            "period_start": inv.period_start.isoformat() if inv.period_start else None,
            "period_end": inv.period_end.isoformat() if inv.period_end else None,
            "pdf_url": inv.pdf_url,
            "created_at": inv.created_at.isoformat() if inv.created_at else None,
        }
        for inv in rows
    ]


async def get_billing_overview(db: AsyncSession, org_id: UUID) -> BillingOverview:
    """An organization's plan, subscription and usage.

    Plan and subscription come from the organization row, which the Stripe
    webhooks keep in sync (tier, status, subscription id, period, cancel at
    period end); the price is the plan's list price. Usage is counted from
    real tables (see ``app.modules.billing.usage``).
    """
    row = await _org_billing_row(db, org_id)
    tier = PlanTier(getattr(row.plan_tier, "value", row.plan_tier) or PlanTier.FREE.value)
    definition = PLAN_DEFINITIONS[tier]
    status = getattr(row.subscription_status, "value", row.subscription_status)

    return BillingOverview(
        org_id=org_id,
        plan_tier=tier.value,
        plan_name=definition.name,
        plan_price=definition.price_monthly / 100.0,
        subscription_status=status,
        stripe_subscription_id=row.stripe_subscription_id,
        has_stripe_customer=bool(row.stripe_customer_id),
        cancel_at_period_end=bool(row.cancel_at_period_end),
        current_period_start=row.current_period_start,
        next_billing=None if row.cancel_at_period_end or tier == PlanTier.FREE else row.current_period_end,
        usage=await _usage(db, org_id, tier),
        invoices=await list_org_invoices(db, org_id, limit=5),
    )


async def get_billing_usage(db: AsyncSession, org_id: UUID) -> dict:
    """An organization's usage against its plan limits (real counts)."""
    row = await _org_billing_row(db, org_id)
    tier = PlanTier(getattr(row.plan_tier, "value", row.plan_tier) or PlanTier.FREE.value)
    return {"org_id": str(org_id), "plan_tier": tier.value, **await _usage(db, org_id, tier)}
