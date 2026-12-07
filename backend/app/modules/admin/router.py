"""FastAPI router for admin endpoints (/api/v1/admin/...).

Every endpoint here is platform-wide: it lists users across all tenants,
manages global feature flags, enumerates every organization and reads the
platform audit log. The guard is therefore ``require_platform_admin`` on the
router (the ``users.is_platform_admin`` bit, read from the database on every
request), so an endpoint added later cannot quietly omit it. An organization
owner or admin who is not a platform administrator gets 403 on all of it —
an org role is the wrong question for a cross-org view.

Admin actions that change something are written to the platform audit log
(``record_audit``, action ``admin.<verb>``) in the same transaction.
"""

from __future__ import annotations

from datetime import datetime
from typing import Any
from uuid import UUID

from fastapi import APIRouter, Depends, Query, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.dependencies import require_platform_admin
from app.database import get_db
from app.modules.admin import dead_letters, schemas, service
from app.schemas.common import MessageResponse

router = APIRouter(dependencies=[Depends(require_platform_admin)])

# The principal of the platform admin making the request (FastAPI caches the
# dependency, so this is the same call the router-level guard made).
PlatformAdmin = Depends(require_platform_admin)


async def _audit(
    db: AsyncSession,
    request: Request,
    actor: dict[str, Any],
    action: str,
    *,
    org_id: UUID | None = None,
    target_type: str | None = None,
    target_id: UUID | str | None = None,
    metadata: dict[str, Any] | None = None,
) -> None:
    await record_audit(
        db,
        actor_user_id=actor["user_id"],
        org_id=org_id,
        action=action,
        target_type=target_type,
        target_id=target_id,
        metadata={"platform_admin": True, **(metadata or {})},
        ip=request.client.host if request.client else None,
    )
    await db.commit()


# ---------------------------------------------------------------------------
# Users
# ---------------------------------------------------------------------------
@router.get(
    "/users",
    response_model=schemas.UserListResponse,
    summary="List all users",
    description="Get a paginated list of all users with optional filtering.",
)
async def list_users(
    limit: int = 50,
    offset: int = 0,
    search: str | None = None,
    tier: str | None = None,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    request = schemas.UserListRequest(limit=limit, offset=offset, search=search, tier=tier)
    return await service.list_users(db, request)


@router.get(
    "/users/{user_id}",
    response_model=schemas.AdminUserDetail,
    summary="Get user detail",
    description="Get detailed information about a specific user.",
)
async def get_user_detail(
    user_id: UUID,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    return await service.get_user_detail(db, user_id)


@router.post(
    "/users/invite",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Invite user",
    description="Invite someone to an organization (the admin's own unless org_id is given).",
)
async def invite_user(
    body: schemas.InviteUserRequest,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    org_id = body.org_id or current_user["org_id"]
    result = await service.invite_user(db, org_id, body, current_user)
    await _audit(
        db,
        request,
        current_user,
        "admin.user_invited",
        org_id=org_id,
        target_type="invitation",
        target_id=result.get("invitation_id"),
        metadata={"role": body.role},
    )
    return MessageResponse(message=result["message"])


@router.patch(
    "/users/{user_id}",
    response_model=MessageResponse,
    summary="Update user",
    description="Update user settings including role and status.",
)
async def update_user(
    user_id: UUID,
    body: schemas.UpdateUserRequest,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    result = await service.update_user(db, user_id, body)
    await _audit(
        db,
        request,
        current_user,
        "admin.user_updated",
        target_type="user",
        target_id=user_id,
        metadata={"role": body.role, "status": body.status},
    )
    return MessageResponse(message=result["message"])


@router.post(
    "/users/{user_id}/reset-password",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Reset user password",
    description="Send the user a password reset email (same flow as forgot-password).",
)
async def reset_user_password(
    user_id: UUID,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    result = await service.reset_user_password(db, user_id)
    await _audit(db, request, current_user, "admin.password_reset_sent", target_type="user", target_id=user_id)
    return MessageResponse(message=result["message"])


async def _deactivate(db: AsyncSession, request: Request, current_user: dict, user_id: UUID) -> MessageResponse:
    result = await service.deactivate_user(db, user_id)
    await _audit(db, request, current_user, "admin.user_deactivated", target_type="user", target_id=user_id)
    return MessageResponse(message=result["message"])


@router.delete(
    "/users/{user_id}",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Deactivate user",
    description="Deactivate a user account.",
)
async def deactivate_user(
    user_id: UUID,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    return await _deactivate(db, request, current_user, user_id)


@router.post(
    "/users/{user_id}/deactivate",
    response_model=MessageResponse,
    status_code=status.HTTP_200_OK,
    summary="Deactivate user",
    description="Deactivate a user account (alternative endpoint).",
)
async def deactivate_user_post(
    user_id: UUID,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    return await _deactivate(db, request, current_user, user_id)


# ---------------------------------------------------------------------------
# Feature flags
# ---------------------------------------------------------------------------
@router.get(
    "/feature-flags",
    response_model=schemas.FeatureFlagsResponse,
    summary="Get feature flags",
    description="All platform feature flags with their per-organization overrides.",
)
async def get_feature_flags(current_user: dict = PlatformAdmin, db: AsyncSession = Depends(get_db)):
    return await service.get_feature_flags(db)


@router.post(
    "/feature-flags",
    response_model=schemas.FeatureFlag,
    status_code=status.HTTP_201_CREATED,
    summary="Create feature flag",
    description="Create a feature flag (409 if the key exists).",
)
async def create_feature_flag(
    body: schemas.FeatureFlagCreateRequest,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    flag = await service.create_feature_flag(
        db, flag_key=body.key, enabled=body.enabled, description=body.description, actor_id=current_user["user_id"]
    )
    await _audit(
        db,
        request,
        current_user,
        "admin.feature_flag_created",
        target_type="feature_flag",
        target_id=body.key,
        metadata={"enabled": body.enabled},
    )
    return flag


@router.put(
    "/feature-flags/{flag_key}",
    response_model=schemas.FeatureFlag,
    summary="Update feature flag",
    description="Enable or disable a feature flag globally (404 for an unknown key).",
)
async def update_feature_flag(
    flag_key: str,
    body: schemas.FeatureFlagUpdateRequest,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    flag = await service.update_feature_flag(
        db, flag_key=flag_key, enabled=body.enabled, description=body.description, actor_id=current_user["user_id"]
    )
    await _audit(
        db,
        request,
        current_user,
        "admin.feature_flag_updated",
        target_type="feature_flag",
        target_id=flag_key,
        metadata={"enabled": body.enabled},
    )
    return flag


@router.delete(
    "/feature-flags/{flag_key}",
    response_model=MessageResponse,
    summary="Delete feature flag",
    description="Delete a feature flag and its per-organization overrides.",
)
async def delete_feature_flag(
    flag_key: str,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    await service.delete_feature_flag(db, flag_key)
    await _audit(
        db, request, current_user, "admin.feature_flag_deleted", target_type="feature_flag", target_id=flag_key
    )
    return MessageResponse(message=f"Feature flag {flag_key} deleted")


@router.put(
    "/feature-flags/{flag_key}/orgs/{org_id}",
    response_model=schemas.FeatureFlag,
    summary="Set organization override",
    description="Turn a feature flag on or off for one organization.",
)
async def set_feature_flag_override(
    flag_key: str,
    org_id: UUID,
    body: schemas.FeatureFlagOverrideRequest,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    flag = await service.set_feature_flag_override(
        db, flag_key, org_id, enabled=body.enabled, actor_id=current_user["user_id"]
    )
    await _audit(
        db,
        request,
        current_user,
        "admin.feature_flag_override_set",
        org_id=org_id,
        target_type="feature_flag",
        target_id=flag_key,
        metadata={"enabled": body.enabled},
    )
    return flag


@router.delete(
    "/feature-flags/{flag_key}/orgs/{org_id}",
    response_model=schemas.FeatureFlag,
    summary="Clear organization override",
    description="Remove an organization's override; it falls back to the global value.",
)
async def clear_feature_flag_override(
    flag_key: str,
    org_id: UUID,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    flag = await service.clear_feature_flag_override(db, flag_key, org_id)
    await _audit(
        db,
        request,
        current_user,
        "admin.feature_flag_override_cleared",
        org_id=org_id,
        target_type="feature_flag",
        target_id=flag_key,
    )
    return flag


# ---------------------------------------------------------------------------
# Stats and activity
# ---------------------------------------------------------------------------
@router.get(
    "/stats",
    response_model=schemas.PlatformStatsResponse,
    summary="Get platform statistics",
    description="Get platform-wide statistics including users, organizations, and books.",
)
async def get_platform_stats(current_user: dict = PlatformAdmin, db: AsyncSession = Depends(get_db)):
    return await service.get_platform_stats(db)


@router.get(
    "/activity",
    response_model=schemas.ActivityLogResponse,
    summary="Get activity log",
    description="Read the platform audit log, newest first, with optional filters.",
)
async def get_activity_log(
    action: str | None = Query(None, max_length=100, description="Exact action, or a prefix ending in '.' or '*'"),
    resource_type: str | None = Query(None, max_length=100, description="Filter by target type"),
    org_id: UUID | None = Query(None, description="Filter by organization"),
    actor_user_id: UUID | None = Query(None, description="Filter by acting user"),
    from_date: datetime | None = Query(None, description="Filter from date (inclusive)"),
    to_date: datetime | None = Query(None, description="Filter to date (inclusive)"),
    limit: int = Query(50, ge=1, le=500, description="Number of entries to return"),
    offset: int = Query(0, ge=0, description="Entries to skip"),
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    filters = schemas.ActivityLogFilters(
        action=action,
        resource_type=resource_type,
        org_id=org_id,
        actor_user_id=actor_user_id,
        from_date=from_date,
        to_date=to_date,
        limit=limit,
        offset=offset,
    )
    return await service.get_activity_log(db, filters)


# ---------------------------------------------------------------------------
# Organizations
# ---------------------------------------------------------------------------
@router.get(
    "/organizations",
    response_model=list[schemas.AdminOrgDetail],
    summary="List organizations",
    description="Get a list of all organizations with details.",
)
async def get_organizations(current_user: dict = PlatformAdmin, db: AsyncSession = Depends(get_db)):
    return await service.get_organizations(db)


@router.get(
    "/organizations/{org_id}",
    response_model=schemas.AdminOrgDetail,
    summary="Get organization detail",
    description="Get detailed information about a specific organization.",
)
async def get_org_detail(org_id: UUID, current_user: dict = PlatformAdmin, db: AsyncSession = Depends(get_db)):
    return await service.get_org_detail(db, org_id)


@router.patch(
    "/organizations/{org_id}",
    response_model=MessageResponse,
    summary="Update organization",
    description="Rename an organization and/or set its feature-flag overrides.",
)
async def update_org(
    org_id: UUID,
    body: schemas.UpdateOrgRequest,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    result = await service.update_org(db, org_id, body, actor_id=current_user["user_id"])
    await _audit(
        db,
        request,
        current_user,
        "admin.organization_updated",
        org_id=org_id,
        target_type="organization",
        target_id=org_id,
        metadata={"name_changed": body.name is not None, "feature_toggles": body.feature_toggles or {}},
    )
    return MessageResponse(message=result["message"])


# ---------------------------------------------------------------------------
# Billing (an organization's: the admin's own unless org_id is given)
# ---------------------------------------------------------------------------
@router.get(
    "/billing",
    response_model=schemas.BillingOverview,
    summary="Get billing overview",
    description="Plan, Stripe subscription state and usage for an organization (default: your own).",
)
async def get_billing_overview(
    org_id: UUID | None = Query(None, description="Organization (default: your own)"),
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    return await service.get_billing_overview(db, org_id or current_user["org_id"])


@router.get(
    "/billing/usage",
    summary="Get billing usage",
    description="Usage against plan limits for an organization (default: your own).",
)
async def get_billing_usage(
    org_id: UUID | None = Query(None, description="Organization (default: your own)"),
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    return await service.get_billing_usage(db, org_id or current_user["org_id"])


@router.get(
    "/billing/invoices",
    summary="Get billing invoices",
    description="Invoices recorded for an organization (default: your own).",
)
async def get_billing_invoices(
    org_id: UUID | None = Query(None, description="Organization (default: your own)"),
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    return {"invoices": await service.list_org_invoices(db, org_id or current_user["org_id"])}


# ---------------------------------------------------------------------------
# Dead-letter queue (Q-04): tasks that failed for good, across all orgs
# ---------------------------------------------------------------------------
@router.get(
    "/dead-letters",
    response_model=schemas.DeadLetterListResponse,
    summary="List dead letters",
    description="Failed tasks, newest first. Payloads are redacted.",
)
async def list_dead_letters(
    status_filter: str | None = Query(None, alias="status", description="pending | retried | discarded"),
    limit: int = Query(50, ge=1, le=200),
    offset: int = Query(0, ge=0),
    current_user: dict = PlatformAdmin,
):
    return dead_letters.list_dead_letters(offset=offset, limit=limit, status=status_filter)


@router.get(
    "/dead-letters/{dl_id}",
    response_model=schemas.DeadLetterItem,
    summary="Get a dead letter",
    description="One failed task with its (redacted) arguments and error.",
)
async def get_dead_letter(dl_id: UUID, current_user: dict = PlatformAdmin):
    return dead_letters.get_dead_letter(str(dl_id))


@router.post(
    "/dead-letters/{dl_id}/replay",
    response_model=schemas.DeadLetterReplayResponse,
    summary="Replay a dead letter",
    description="Re-enqueue the original task with its original arguments and a new idempotency key.",
)
async def replay_dead_letter(
    dl_id: UUID,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    dl, key = dead_letters.replay_dead_letter(str(dl_id), actor_id=str(current_user["user_id"]))
    await _audit(
        db,
        request,
        current_user,
        "admin.dlq_replayed",
        org_id=dead_letters.audit_org_id(dl),
        target_type="dead_letter",
        target_id=dl.id,
        metadata={"task": dl.source_name, "new_task_id": dl.replay_task_id, "idempotency_key": key},
    )
    return schemas.DeadLetterReplayResponse(
        dead_letter=dead_letters.to_item(dl), task_id=dl.replay_task_id, idempotency_key=key
    )


@router.post(
    "/dead-letters/{dl_id}/discard",
    response_model=schemas.DeadLetterItem,
    summary="Discard a dead letter",
    description="Mark a failed task as discarded: kept for the record, never replayed.",
)
async def discard_dead_letter(
    dl_id: UUID,
    request: Request,
    current_user: dict = PlatformAdmin,
    db: AsyncSession = Depends(get_db),
):
    dl = dead_letters.discard_dead_letter(str(dl_id), actor_id=str(current_user["user_id"]))
    await _audit(
        db,
        request,
        current_user,
        "admin.dlq_discarded",
        org_id=dead_letters.audit_org_id(dl),
        target_type="dead_letter",
        target_id=dl.id,
        metadata={"task": dl.source_name},
    )
    return dead_letters.to_item(dl)
