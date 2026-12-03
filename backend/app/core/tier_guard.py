"""Tier-based access control middleware for module gating.

Provides FastAPI dependencies that verify an organization's subscription tier
has access to a requested module based on module tier requirements.

Usage::

    from app.core.tier_guard import require_module

    @router.get("/competitors/analyze")
    async def analyze(user=Depends(require_module("competitor-finder"))):
        ...
"""

from __future__ import annotations

import re
from collections.abc import Callable
from typing import cast
from uuid import UUID

from fastapi import Depends, HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.requests import HTTPConnection

from app.config import get_settings
from app.core.dependencies import get_current_user
from app.core.exceptions import AppException
from app.database import get_db
from app.models.organization import Organization
from app.schemas.common import PlanTier

# ---- Simple module tier registry ----
# Maps module slugs to the minimum tier required.
_TIER_ORDER = [PlanTier.FREE, PlanTier.STARTER, PlanTier.PRO, PlanTier.BUSINESS, PlanTier.ENTERPRISE]

MODULE_TIERS: dict[str, PlanTier] = {
    "admin": PlanTier.FREE,  # all tiers can reach admin (role check happens inside)
    "settings": PlanTier.FREE,
    "agents": PlanTier.FREE,
    "notifications": PlanTier.FREE,
    "market-intelligence": PlanTier.FREE,
    "knowledge-vault": PlanTier.FREE,
    "ai-writing": PlanTier.FREE,
    "style-cloning": PlanTier.STARTER,
    "production-pipeline": PlanTier.STARTER,
    "publishing-ops": PlanTier.STARTER,
    "kdp-validation": PlanTier.STARTER,
    "product-page": PlanTier.PRO,
    "pricing-automation": PlanTier.PRO,
    "competitor-finder": PlanTier.PRO,
    "marketing": PlanTier.PRO,
    "advertising": PlanTier.PRO,
    "review-intelligence": PlanTier.PRO,
    "analytics": PlanTier.BUSINESS,
    "portfolio-economics": PlanTier.BUSINESS,
    "cover-design": PlanTier.BUSINESS,
    "chrome-extension": PlanTier.ENTERPRISE,
}


def _tier_includes(org_tier: PlanTier, required_tier: PlanTier) -> bool:
    """Return True if org_tier >= required_tier in the tier hierarchy."""
    try:
        return _TIER_ORDER.index(org_tier) >= _TIER_ORDER.index(required_tier)
    except ValueError:
        return False


async def _get_org_tier(
    db: AsyncSession,
    org_id: UUID,
) -> PlanTier:
    """Fetch the organization's current plan tier."""
    result = await db.execute(
        select(Organization.plan_tier).where(Organization.id == org_id, Organization.deleted_at.is_(None))
    )
    tier = result.scalar_one_or_none()

    if tier is None:
        raise HTTPException(
            status_code=status.HTTP_404_NOT_FOUND,
            detail="Organization not found",
        )

    # Convert string to PlanTier if needed
    if isinstance(tier, str):
        try:
            return PlanTier(tier)
        except ValueError:
            return PlanTier.FREE
    return tier


def require_module(module_slug: str) -> Callable:
    """Create a FastAPI dependency that enforces module access based on tier.

    Args:
        module_slug: The module slug (e.g., "competitor-finder")

    Returns:
        A FastAPI dependency function

    Raises:
        ValueError: If the slug is not in MODULE_TIERS. Defaulting an unknown
            slug to FREE would let a typo in a router quietly open a paid
            module to every tier, so this fails loudly at import time.
    """
    if module_slug not in MODULE_TIERS:
        raise ValueError(f"Unknown module slug: {module_slug}")
    required_tier = MODULE_TIERS[module_slug]

    async def _tier_checker(
        current_user: dict = Depends(get_current_user),
        db: AsyncSession = Depends(get_db),
    ) -> dict:
        """Inner dependency that checks tier access."""
        org_id = current_user.get("org_id")

        if org_id is None:
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail="User must belong to an organization to access this module",
            )

        org_tier = await _get_org_tier(db, org_id)

        if not _tier_includes(org_tier, required_tier):
            raise HTTPException(
                status_code=status.HTTP_403_FORBIDDEN,
                detail=(
                    f"Module '{module_slug}' requires {required_tier.value} tier or higher. "
                    f"Current tier: {org_tier.value}"
                ),
            )

        return current_user

    return _tier_checker


# ---------------------------------------------------------------------------
# App-wide tier hook (P-00 mounts it in main.py; P-19 fills it)
# ---------------------------------------------------------------------------

# Path prefixes (after the API prefix) that are NEVER gated, whatever the
# module table says: signing in, paying, health, the caller's own settings and
# org, and the core workspace. Checked first, so a mapping added below can
# never lock an org out of the page it needs to upgrade.
NEVER_GATED_PREFIXES: tuple[str, ...] = (
    "/auth",
    "/health",
    "/billing",
    "/settings",
    "/admin",
    "/orgs",
    "/users",
    "/team",
    "/projects",
    "/dashboard",
    "/search",
    "/storage",
    "/activity",
    "/notifications",
    "/privacy",
    "/preferences",
    "/public",
    "/docs",
    "/redoc",
    "/openapi.json",
    "/ws",
)

# Path (after the API prefix) -> module slug in MODULE_TIERS. Ordered: the
# first match wins, so the more specific patterns come first (the KDP
# validator lives under /publishing; book metadata is a publishing route under
# the writing module's /books prefix). A path no pattern matches is not gated.
MODULE_PATHS: tuple[tuple[re.Pattern[str], str], ...] = tuple(
    (re.compile(pattern), slug)
    for pattern, slug in (
        (r"^/publishing/(validate|compliance-scan)(/|$)", "kdp-validation"),
        (r"^/books/[^/]+/metadata(/|$)", "publishing-ops"),
        (r"^/publishing(/|$)", "publishing-ops"),
        (r"^/style-profiles(/|$)", "style-cloning"),
        (r"^/pipelines(/|$)", "production-pipeline"),
        (r"^/product-page(/|$)", "product-page"),
        (r"^/pricing(/|$)", "pricing-automation"),
        (r"^/competitors(/|$)", "competitor-finder"),
        (r"^/marketing(/|$)", "marketing"),
        (r"^/ads(/|$)", "advertising"),
        (r"^/reviews(/|$)", "review-intelligence"),
        (r"^/analytics(/|$)", "analytics"),
        (r"^/(portfolio|audience|seasonal)(/|$)", "portfolio-economics"),
        (r"^/covers(/|$)", "cover-design"),
        (r"^/extension(/|$)", "chrome-extension"),
        (r"^/agents(/|$)", "agents"),
        (r"^/market(/|$)", "market-intelligence"),
        (r"^/knowledge(/|$)", "knowledge-vault"),
    )
)

UPGRADE_PATH = "/settings/billing"

# Request-scoped cache key on ``request.state``: the org plan is looked up at
# most once per request.
_STATE_KEY = "tier_guard_plan"


def module_for_path(path: str) -> str | None:
    """Return the MODULE_TIERS slug that gates ``path``, or None if ungated."""
    prefix = get_settings().API_V1_PREFIX
    if not path.startswith(prefix + "/"):
        return None  # /health, /metrics, docs: outside the API, never gated
    rest = path[len(prefix) :]
    for never in NEVER_GATED_PREFIXES:
        if rest == never or rest.startswith(never + "/"):
            return None
    for pattern, slug in MODULE_PATHS:
        if pattern.match(rest):
            return slug
    return None


def _bearer_token(request: HTTPConnection) -> str | None:
    auth = request.headers.get("authorization", "")
    scheme, _, credential = auth.partition(" ")
    if scheme.lower() == "bearer" and credential.strip():
        return credential.strip()
    if request.scope.get("type") == "websocket":
        return request.query_params.get("token") or None
    return None


async def _caller_plan(request: HTTPConnection) -> PlanTier | None:
    """The caller's org plan, or None when the caller is not authenticated.

    Authenticates with the same ``resolve_principal`` check as
    ``get_current_user`` (JWT bound to a live session, or an API key), so a
    forged or revoked token never reaches a plan lookup. An unauthenticated
    request returns None: the route's own auth dependency answers it with 401
    — gating it here would turn "sign in" into "upgrade". Reads only
    ``users``/``user_sessions``/``organizations`` (not tenant tables), so it
    is safe before the tenant context is set. Cached on ``request.state``.
    """
    state = request.state
    if hasattr(state, _STATE_KEY):
        return cast("PlanTier | None", getattr(state, _STATE_KEY))

    plan: PlanTier | None = None
    token = _bearer_token(request)
    if token:
        from app.core.dependencies import connection_db, resolve_principal

        async with connection_db(request) as db:
            try:
                principal = await resolve_principal(db, token)
            except HTTPException:
                principal = None
            if principal is not None:
                raw = (
                    await db.execute(
                        select(Organization.plan_tier).where(
                            Organization.id == principal["org_id"], Organization.deleted_at.is_(None)
                        )
                    )
                ).scalar_one_or_none()
                plan = _coerce_tier(raw) if raw is not None else PlanTier.FREE
    setattr(state, _STATE_KEY, plan)
    return plan


def _coerce_tier(raw: object) -> PlanTier:
    value = getattr(raw, "value", raw)
    try:
        return PlanTier(str(value))
    except ValueError:
        return PlanTier.FREE


async def enforce(request: HTTPConnection) -> None:
    """Gate every request by the caller's plan. Called once per request/websocket.

    Mounted app-wide by main.py. Steps:

    1. ``settings.tier_enforcement_enabled`` false (the default under
       ENVIRONMENT=test) → no-op.
    2. Map the path to a module (``module_for_path``). Ungated paths — auth,
       health, billing, settings, admin, the core workspace, public routes and
       anything unmapped — and FREE modules return without touching the DB.
    3. Authenticate the caller and read the org plan (once per request). An
       unauthenticated caller passes through to the route's 401.
    4. Plan below the module's tier → 402 ``PLAN_UPGRADE_REQUIRED`` naming the
       module, the tier it needs, the current tier, and where to upgrade.
    """
    if not get_settings().tier_enforcement_enabled:
        return
    slug = module_for_path(request.url.path)
    if slug is None:
        return
    required = MODULE_TIERS[slug]
    if required == PlanTier.FREE:
        return
    plan = await _caller_plan(request)
    if plan is None or _tier_includes(plan, required):
        return
    raise AppException(
        status_code=status.HTTP_402_PAYMENT_REQUIRED,
        code="PLAN_UPGRADE_REQUIRED",
        message=(
            f"The {slug} module needs the {required.value.title()} plan or higher; "
            f"your organization is on {plan.value.title()}. Upgrade at {UPGRADE_PATH}."
        ),
        details=[
            {
                "module": slug,
                "required_tier": required.value,
                "current_tier": plan.value,
                "upgrade_path": UPGRADE_PATH,
            }
        ],
    )
