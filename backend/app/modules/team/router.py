"""Team management API (P-04 / roadmap P-21), mounted by ``main.py`` at ``/api/v1/team``.

Everything here acts on the caller's own organization (from the token), so no
route takes an org id and none can be pointed at another org. Roles are the
single ``UserRole`` vocabulary (owner/admin/editor/writer/viewer).

Every member may see the member list. Only owners and admins may change roles,
remove members or see/manage invitations. The three ``/invitations/preview``,
``/invitations/accept`` and ``/invitations/accept-new`` routes are the
invitee's side and are looked up by the invitation token, sent in the body.

Do not add an ``include_router`` call anywhere else -- the registration block
in ``main.py`` is frozen.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Request, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.organization import schemas, service

router = APIRouter()

# D-3 role vocabulary; module-local on purpose (no shared constants file).
MANAGE_ROLES = ("owner", "admin")


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------


@router.get(
    "/members",
    response_model=schemas.TeamMembersResponse,
    summary="List team members",
    description="Members of your organization with their roles. Any member.",
)
async def list_team_members(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    members = await service.list_members(db, current_user["org_id"])
    return schemas.TeamMembersResponse(
        members=members.members,
        total=members.total,
        current_user_id=current_user["user_id"],
        current_role=current_user["role"],
        can_manage=current_user["role"] in MANAGE_ROLES,
    )


@router.patch(
    "/members/{user_id}",
    response_model=schemas.MemberResponse,
    summary="Change a member's role",
    description="Owner or admin. Only an owner can grant or change the owner role; the last owner cannot be demoted.",
)
async def change_member_role(
    user_id: UUID,
    body: schemas.RoleChangeRequest,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.change_member_role(db, current_user["org_id"], user_id, body.role, current_user)


@router.delete(
    "/members/{user_id}",
    response_model=schemas.MemberRemovedResponse,
    summary="Remove a member",
    description=(
        "Owner or admin. The member loses access at once: their sessions are revoked and the API keys "
        "they created here are deactivated. They keep their account in a personal workspace."
    ),
)
async def remove_member(
    user_id: UUID,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.remove_member(db, current_user["org_id"], user_id, current_user)


# ---------------------------------------------------------------------------
# Invitations (managing side)
# ---------------------------------------------------------------------------


@router.get(
    "/invitations",
    response_model=schemas.InvitationListResponse,
    summary="List pending invitations",
    description="Owner or admin.",
)
async def list_invitations(
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.list_invitations(db, current_user["org_id"])


@router.post(
    "/invitations",
    response_model=schemas.InvitationResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Invite someone",
    description="Owner or admin. Persists the invitation and emails a link valid for 7 days.",
)
async def create_invitation(
    body: schemas.InvitationCreateRequest,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.create_invitation(db, current_user["org_id"], str(body.email), body.role, current_user)


@router.post(
    "/invitations/{invitation_id}/resend",
    response_model=schemas.InvitationResponse,
    summary="Resend an invitation",
    description="Owner or admin. Issues a new link (the old one stops working) and renews the expiry.",
)
async def resend_invitation(
    invitation_id: UUID,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.resend_invitation(db, current_user["org_id"], invitation_id, current_user)


@router.delete(
    "/invitations/{invitation_id}",
    response_model=schemas.InvitationResponse,
    summary="Revoke an invitation",
    description="Owner or admin.",
)
async def revoke_invitation(
    invitation_id: UUID,
    current_user: dict = Depends(require_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.revoke_invitation(db, current_user["org_id"], invitation_id, current_user)


# ---------------------------------------------------------------------------
# Invitations (invitee's side)
# ---------------------------------------------------------------------------


@router.post(
    "/invitations/preview",
    response_model=schemas.InvitationPreviewResponse,
    summary="Look up an invitation by its token",
    description="Public. 404 for an unknown, revoked or used token; 410 once expired.",
)
async def preview_invitation(body: schemas.InvitationTokenRequest, db: AsyncSession = Depends(get_db)):
    return await service.preview_invitation(db, body.token)


@router.post(
    "/invitations/accept",
    response_model=schemas.InvitationAcceptedResponse,
    summary="Accept an invitation as the signed-in user",
    description=(
        "The invitation must be addressed to your email. You move into the inviting organization with the "
        "invited role; your sessions are revoked, so sign in again."
    ),
)
async def accept_invitation(
    body: schemas.InvitationTokenRequest,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    return await service.accept_invitation_existing(db, body.token, current_user)


@router.post(
    "/invitations/accept-new",
    response_model=None,
    status_code=status.HTTP_201_CREATED,
    summary="Accept an invitation by creating an account",
    description="Public. Creates the account in the inviting organization and signs it in.",
)
async def accept_invitation_new(
    body: schemas.InvitationAcceptNewRequest,
    request: Request,
    db: AsyncSession = Depends(get_db),
):
    return await service.accept_invitation_new(
        db,
        body.token,
        name=body.name,
        password=body.password,
        user_agent=request.headers.get("user-agent"),
        ip_address=request.client.host if request.client else None,
    )
