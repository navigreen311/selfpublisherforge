"""FastAPI router for organization endpoints (/api/v1/orgs/...).

Route shadowing
---------------
``main.py`` mounts ``users_router`` (prefix ``/api/v1``) *before* this router
(prefix ``/api/v1/orgs``), and users_router declares ``GET /orgs/{org_id}``,
``GET /orgs/{org_id}/members`` and ``DELETE /orgs/{org_id}/members/{user_id}``.
This router used to declare the same three; Starlette always matched the
users_router copy first, so these were dead code that looked live. They have
been removed rather than kept as decoys. Members, roles and invitations are
served without ambiguity by the team router (``/api/v1/team/...``), which works
on the caller's own organization. The users_router copies belong to P-01
(see PARALLEL_BUILD_ESCALATION.md).

What remains here is not shadowed: ``PUT /orgs/{org_id}`` (users_router has
PATCH) and the ``/orgs/{org_id}/invitations`` family.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, HTTPException, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role
from app.database import get_db
from app.modules.organization import schemas, service

router = APIRouter()

# D-3 role vocabulary; module-local on purpose (no shared constants file).
MANAGE_ROLES = ("owner", "admin")


def _assert_same_org(current_user: dict, org_id: UUID) -> None:
    if current_user["org_id"] != org_id:
        raise HTTPException(status_code=status.HTTP_403_FORBIDDEN, detail="Access denied")


@router.put(
    "/{org_id}",
    response_model=schemas.OrganizationResponse,
    summary="Update organization",
    description="Update organization name and description. Owner or admin.",
)
async def update_organization(
    org_id: UUID,
    body: schemas.OrganizationUpdateRequest,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    _assert_same_org(current_user, org_id)
    return await service.update_organization(db, org_id=org_id, name=body.name, description=body.description)


@router.post(
    "/{org_id}/invitations",
    response_model=schemas.InvitationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create invitation",
    description="Invite someone to join the organization with a role. Owner or admin.",
)
async def create_invitation(
    org_id: UUID,
    body: schemas.InvitationCreateRequest,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    _assert_same_org(current_user, org_id)
    return await service.create_invitation(db, org_id, str(body.email), body.role, current_user)


@router.get(
    "/{org_id}/invitations",
    response_model=schemas.InvitationListResponse,
    summary="List invitations",
    description="Pending invitations of the organization. Owner or admin.",
)
async def list_invitations(
    org_id: UUID,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    _assert_same_org(current_user, org_id)
    return await service.list_invitations(db, org_id)


@router.post(
    "/{org_id}/invitations/{invitation_id}/resend",
    response_model=schemas.InvitationResponse,
    summary="Resend invitation",
    description="Issue a fresh link (the old one stops working) and email it again. Owner or admin.",
)
async def resend_invitation(
    org_id: UUID,
    invitation_id: UUID,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    _assert_same_org(current_user, org_id)
    return await service.resend_invitation(db, org_id, invitation_id, current_user)


@router.delete(
    "/{org_id}/invitations/{invitation_id}",
    response_model=schemas.InvitationResponse,
    summary="Revoke invitation",
    description="Revoke a pending invitation. Owner or admin.",
)
async def revoke_invitation(
    org_id: UUID,
    invitation_id: UUID,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    _assert_same_org(current_user, org_id)
    return await service.revoke_invitation(db, org_id, invitation_id, current_user)
