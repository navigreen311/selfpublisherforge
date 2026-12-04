"""Organization service -- org details, members, roles and invitations.

The membership model
--------------------
A user belongs to exactly one organization (``users.org_id``; ``users.email``
is globally unique). So:

* **Accepting an invitation as an existing user** moves that user into the
  inviting organization with the invited role. Every token they hold names the
  old organization, so their sessions are revoked and they sign in again.
  Refused while they are the last owner of an organization that still has
  other members (that org would be left without anyone able to manage it).
* **Accepting as a new person** creates the account directly in the inviting
  organization; the invitation token, delivered to that address, stands in
  for email verification.
* **Removing a member** detaches them into a fresh personal workspace of their
  own (they keep their account and can still sign in, but see nothing of the
  org that removed them), revokes every session they hold, and deactivates
  the API keys they created in the org -- they have seen those raw keys.

Who may manage members
----------------------
Only owners and admins. Only an owner may grant the owner role or act on an
owner. The last owner of an organization can be neither removed nor demoted.

Every invitation create/resend/revoke/accept, member removal and role change
is written to the platform audit log (``record_audit``). Email addresses are
never put in audit metadata (the log is kept forever); the invitation id is.
"""

from __future__ import annotations

import hashlib
import html
import logging
import re
import secrets
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID, uuid4

from sqlalchemy import func, select, update
from sqlalchemy.ext.asyncio import AsyncSession
from starlette.concurrency import run_in_threadpool

from app.config import get_settings
from app.core.audit import record_audit
from app.core.exceptions import AppException
from app.core.security import hash_password
from app.core.tenant import tenant_bypass
from app.models.organization import Organization
from app.models.user import ApiKey, User, UserRole
from app.modules.notifications.email import send_transactional_email
from app.modules.organization.schemas import (
    InvitationListResponse,
    InvitationPreviewResponse,
    InvitationResponse,
    MemberListResponse,
    MemberRemovedResponse,
    MemberResponse,
    OrganizationResponse,
)
from app.modules.team.models import TeamInvitation

logger = logging.getLogger(__name__)

# D-3 role vocabulary; module-local on purpose (no shared constants file).
MANAGE_ROLES = ("owner", "admin")
ALL_ROLES = ("owner", "admin", "editor", "writer", "viewer")

INVITATION_TTL = timedelta(days=7)


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime) -> datetime:
    """SQLite hands back naive datetimes for timezone-aware columns."""
    return value if value.tzinfo is not None else value.replace(tzinfo=UTC)


def _role_value(role: Any) -> str:
    return str(role.value) if hasattr(role, "value") else str(role)


def hash_invitation_token(raw: str) -> str:
    """SHA-256 hex digest of a raw invitation token (what the table stores)."""
    return hashlib.sha256(raw.encode()).hexdigest()


def _new_token() -> tuple[str, str]:
    raw = secrets.token_urlsafe(32)
    return raw, hash_invitation_token(raw)


def _forbidden(code: str, message: str) -> AppException:
    return AppException(status_code=403, code=code, message=message)


def _require_manager(actor: dict[str, Any]) -> str:
    role = str(actor.get("role"))
    if role not in MANAGE_ROLES:
        raise _forbidden("FORBIDDEN", "Only an owner or admin can manage members")
    return role


def _assert_can_grant(actor_role: str, role: str) -> None:
    if role not in ALL_ROLES:
        raise AppException(status_code=422, code="INVALID_ROLE", message=f"Unknown role: {role}")
    if role == "owner" and actor_role != "owner":
        raise _forbidden("ROLE_ESCALATION", "Only an owner can grant the owner role")


def _assert_can_act_on(actor_role: str, target_role: str) -> None:
    if target_role == "owner" and actor_role != "owner":
        raise _forbidden("ROLE_ESCALATION", "Only an owner can change or remove an owner")


def _invitation_status(inv: TeamInvitation, now: datetime | None = None) -> str:
    if inv.status == "pending" and _aware(inv.expires_at) <= (now or _now()):
        return "expired"
    return inv.status


def _to_invitation_response(inv: TeamInvitation, *, email_sent: bool | None = None) -> InvitationResponse:
    return InvitationResponse(
        id=inv.id,
        email=inv.email,
        role=inv.role,  # type: ignore[arg-type]
        status=_invitation_status(inv),  # type: ignore[arg-type]
        invited_at=_aware(inv.created_at) if inv.created_at else _now(),
        expires_at=_aware(inv.expires_at),
        invited_by=inv.invited_by,
        last_sent_at=_aware(inv.last_sent_at) if inv.last_sent_at else None,
        send_count=inv.send_count or 0,
        email_sent=email_sent,
    )


async def _get_org_row(db: AsyncSession, org_id: UUID) -> Organization:
    org = (await db.execute(select(Organization).where(Organization.id == org_id))).scalar_one_or_none()
    if not org:
        raise AppException(status_code=404, code="ORGANIZATION_NOT_FOUND", message="Organization not found")
    return org


async def _get_member(db: AsyncSession, org_id: UUID, user_id: UUID) -> User:
    user = (
        await db.execute(select(User).where(User.id == user_id, User.org_id == org_id, User.deleted_at.is_(None)))
    ).scalar_one_or_none()
    if not user:
        raise AppException(status_code=404, code="MEMBER_NOT_FOUND", message="Member not found in this organization")
    return user


async def _owner_count(db: AsyncSession, org_id: UUID, *, excluding: UUID | None = None) -> int:
    stmt = select(func.count(User.id)).where(
        User.org_id == org_id,
        User.role == UserRole.OWNER,
        User.deleted_at.is_(None),
        User.is_active.is_(True),
    )
    if excluding is not None:
        stmt = stmt.where(User.id != excluding)
    return int((await db.execute(stmt)).scalar() or 0)


async def _other_member_count(db: AsyncSession, org_id: UUID, user_id: UUID) -> int:
    stmt = select(func.count(User.id)).where(User.org_id == org_id, User.id != user_id, User.deleted_at.is_(None))
    return int((await db.execute(stmt)).scalar() or 0)


def _workspace_slug(name: str, org_id: UUID) -> str:
    base = re.sub(r"[^a-z0-9]+", "-", name.lower()).strip("-")[:60]
    suffix = org_id.hex[:8]
    return f"{base}-{suffix}" if base else f"workspace-{suffix}"


async def _revoke_member_access(db: AsyncSession, *, org_id: UUID, user_id: UUID) -> tuple[int, int]:
    """Revoke every session of ``user_id`` and their API keys in ``org_id``.

    Session revocation is the users module's own function (P-01 owns it).
    """
    from app.modules.users.service import UserService

    sessions = await UserService.revoke_other_sessions(db, user_id, None)
    keys = await db.execute(
        update(ApiKey)
        .where(ApiKey.org_id == org_id, ApiKey.created_by == user_id, ApiKey.is_active.is_(True))
        .values(is_active=False, updated_at=_now())
    )
    return int(sessions), int(keys.rowcount or 0)  # type: ignore[attr-defined]


# ---------------------------------------------------------------------------
# Organization details
# ---------------------------------------------------------------------------


def _to_org_response(org: Organization) -> OrganizationResponse:
    return OrganizationResponse(
        id=org.id,
        name=org.name,
        description=org.description,
        tier=org.plan_tier,
        created_at=org.created_at,
        updated_at=org.updated_at,
    )


async def get_organization(db: AsyncSession, org_id: UUID) -> OrganizationResponse:
    """Get organization by ID. Raises 404 ORGANIZATION_NOT_FOUND."""
    return _to_org_response(await _get_org_row(db, org_id))


async def update_organization(
    db: AsyncSession,
    org_id: UUID,
    name: str | None = None,
    description: str | None = None,
) -> OrganizationResponse:
    """Update organization name/description. Raises 404 ORGANIZATION_NOT_FOUND."""
    org = await _get_org_row(db, org_id)
    if name is not None:
        org.name = name
    if description is not None:
        org.description = description
    org.updated_at = _now()
    await db.commit()
    await db.refresh(org)
    return _to_org_response(org)


# ---------------------------------------------------------------------------
# Members
# ---------------------------------------------------------------------------


async def list_members(db: AsyncSession, org_id: UUID) -> MemberListResponse:
    """List the organization's members (not soft-deleted), oldest first."""
    query = select(User).where(User.org_id == org_id, User.deleted_at.is_(None)).order_by(User.created_at)
    users = (await db.execute(query)).scalars().all()
    members = [
        MemberResponse(
            id=user.id,
            user_id=user.id,
            email=user.email,
            name=user.name,
            role=_role_value(user.role),  # type: ignore[arg-type]
            joined_at=user.created_at,
        )
        for user in users
    ]
    return MemberListResponse(members=members, total=len(members))


async def change_member_role(
    db: AsyncSession,
    org_id: UUID,
    user_id: UUID,
    new_role: str,
    actor: dict[str, Any],
) -> MemberResponse:
    """Change a member's role (owner/admin; owner-only for anything owner)."""
    actor_role = _require_manager(actor)
    _assert_can_grant(actor_role, new_role)
    user = await _get_member(db, org_id, user_id)
    old_role = _role_value(user.role)
    _assert_can_act_on(actor_role, old_role)

    if old_role == "owner" and new_role != "owner" and await _owner_count(db, org_id, excluding=user.id) == 0:
        raise AppException(
            status_code=409,
            code="LAST_OWNER",
            message="An organization must keep at least one owner; promote someone else first",
        )

    if old_role != new_role:
        user.role = UserRole(new_role)
        await db.flush()
        await record_audit(
            db,
            actor_user_id=actor["user_id"],
            org_id=org_id,
            action="member.role_changed",
            target_type="user",
            target_id=user.id,
            metadata={"old_role": old_role, "new_role": new_role},
        )

    return MemberResponse(
        id=user.id,
        user_id=user.id,
        email=user.email,
        name=user.name,
        role=new_role,  # type: ignore[arg-type]
        joined_at=user.created_at,
    )


async def remove_member(
    db: AsyncSession,
    org_id: UUID,
    user_id: UUID,
    actor: dict[str, Any],
) -> MemberRemovedResponse:
    """Remove a member: detach them into a personal workspace and revoke their access."""
    actor_role = _require_manager(actor)
    if str(user_id) == str(actor.get("user_id")):
        raise AppException(status_code=400, code="SELF_REMOVE", message="You cannot remove yourself")

    user = await _get_member(db, org_id, user_id)
    old_role = _role_value(user.role)
    _assert_can_act_on(actor_role, old_role)
    if old_role == "owner" and await _owner_count(db, org_id, excluding=user.id) == 0:
        raise AppException(status_code=409, code="LAST_OWNER", message="The last owner cannot be removed")

    # Detach: a user always belongs to exactly one org, so give them their own.
    workspace_id = uuid4()
    workspace_name = f"{user.name}'s workspace"[:255]
    db.add(Organization(id=workspace_id, name=workspace_name, slug=_workspace_slug(workspace_name, workspace_id)))
    await db.flush()
    user.org_id = workspace_id
    user.role = UserRole.OWNER
    await db.flush()

    sessions_revoked, keys_revoked = await _revoke_member_access(db, org_id=org_id, user_id=user.id)

    await record_audit(
        db,
        actor_user_id=actor["user_id"],
        org_id=org_id,
        action="member.removed",
        target_type="user",
        target_id=user.id,
        metadata={"role": old_role, "sessions_revoked": sessions_revoked, "api_keys_revoked": keys_revoked},
    )
    await db.flush()
    return MemberRemovedResponse(
        user_id=user.id,
        sessions_revoked=sessions_revoked,
        api_keys_revoked=keys_revoked,
        message="Member removed",
    )


# ---------------------------------------------------------------------------
# Invitations -- managed by owners/admins of the org
# ---------------------------------------------------------------------------


async def _send_invitation_email(*, org_name: str, email: str, raw_token: str) -> bool:
    """Send the invitation through the notifications email path.

    The template interpolates into HTML, so every value is escaped here: the
    org name is chosen by the inviter. The link carries the token in the
    URL fragment, which browsers never send to a server or in a Referer.
    """
    settings = get_settings()
    if settings.SENDGRID_API_KEY in ("", "YOUR_SENDGRID_API_KEY_HERE"):
        # Not configured (dev/test): report it honestly instead of calling out.
        logger.warning("Invitation email not sent: SENDGRID_API_KEY is not configured")
        return False
    invite_url = f"{settings.FRONTEND_URL.rstrip('/')}/register/invite#token={raw_token}"
    plain_org = re.sub(r"[\r\n]+", " ", org_name)
    context = {
        "name": html.escape(email.split("@")[0]),
        "org_name": html.escape(plain_org),
        "invite_url": html.escape(invite_url, quote=True),
    }
    try:
        sent = await run_in_threadpool(
            send_transactional_email,
            email,
            "team_invite",
            context,
            subject_override=f"You've been invited to join {plain_org}",
        )
    except Exception:  # the invitation stands; the caller can resend
        logger.exception("Invitation email could not be sent")
        return False
    return bool(sent)


async def _pending_for_email(db: AsyncSession, org_id: UUID, email: str) -> TeamInvitation | None:
    return (
        await db.execute(
            select(TeamInvitation).where(
                TeamInvitation.org_id == org_id,
                TeamInvitation.email == email,
                TeamInvitation.status == "pending",
            )
        )
    ).scalar_one_or_none()


async def create_invitation(
    db: AsyncSession,
    org_id: UUID,
    email: str,
    role: str,
    actor: dict[str, Any],
) -> InvitationResponse:
    """Persist an invitation (token stored hashed), email it, audit it."""
    actor_role = _require_manager(actor)
    _assert_can_grant(actor_role, role)
    email = email.strip().lower()
    org = await _get_org_row(db, org_id)

    member = (
        await db.execute(
            select(User.id).where(User.org_id == org_id, func.lower(User.email) == email, User.deleted_at.is_(None))
        )
    ).first()
    if member:
        raise AppException(status_code=409, code="ALREADY_MEMBER", message="That person is already a member")

    existing = await _pending_for_email(db, org_id, email)
    if existing is not None:
        if _invitation_status(existing) == "pending":
            raise AppException(
                status_code=409,
                code="INVITE_EXISTS",
                message="A pending invitation already exists for this email; resend it instead",
            )
        existing.status = "expired"
        await db.flush()

    raw, token_hash = _new_token()
    now = _now()
    inv = TeamInvitation(
        id=uuid4(),
        org_id=org_id,
        email=email,
        role=role,
        token_hash=token_hash,
        status="pending",
        expires_at=now + INVITATION_TTL,
        invited_by=actor["user_id"],
        last_sent_at=now,
        send_count=1,
        created_at=now,
    )
    db.add(inv)
    await db.flush()
    await record_audit(
        db,
        actor_user_id=actor["user_id"],
        org_id=org_id,
        action="invitation.created",
        target_type="team_invitation",
        target_id=inv.id,
        metadata={"role": role},
    )
    sent = await _send_invitation_email(org_name=org.name, email=email, raw_token=raw)
    return _to_invitation_response(inv, email_sent=sent)


async def list_invitations(db: AsyncSession, org_id: UUID) -> InvitationListResponse:
    """Pending invitations of the org (an expired one is reported as ``expired``)."""
    rows = (
        (
            await db.execute(
                select(TeamInvitation)
                .where(TeamInvitation.org_id == org_id, TeamInvitation.status == "pending")
                .order_by(TeamInvitation.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    invitations = [_to_invitation_response(r) for r in rows]
    return InvitationListResponse(invitations=invitations, total=len(invitations))


async def _get_pending_invitation(db: AsyncSession, org_id: UUID, invitation_id: UUID) -> TeamInvitation:
    inv = (
        await db.execute(
            select(TeamInvitation).where(
                TeamInvitation.id == invitation_id,
                TeamInvitation.org_id == org_id,
                TeamInvitation.status == "pending",
            )
        )
    ).scalar_one_or_none()
    if inv is None:
        raise AppException(status_code=404, code="INVITATION_NOT_FOUND", message="Invitation not found")
    return inv


async def revoke_invitation(
    db: AsyncSession, org_id: UUID, invitation_id: UUID, actor: dict[str, Any]
) -> InvitationResponse:
    """Revoke a pending invitation; its token stops working at once."""
    actor_role = _require_manager(actor)
    inv = await _get_pending_invitation(db, org_id, invitation_id)
    _assert_can_grant(actor_role, inv.role)
    inv.status = "revoked"
    inv.revoked_at = _now()
    inv.revoked_by = actor["user_id"]
    await db.flush()
    await record_audit(
        db,
        actor_user_id=actor["user_id"],
        org_id=org_id,
        action="invitation.revoked",
        target_type="team_invitation",
        target_id=inv.id,
    )
    return _to_invitation_response(inv)


async def resend_invitation(
    db: AsyncSession, org_id: UUID, invitation_id: UUID, actor: dict[str, Any]
) -> InvitationResponse:
    """Issue a fresh token (the old link dies), renew the expiry, email again."""
    actor_role = _require_manager(actor)
    inv = await _get_pending_invitation(db, org_id, invitation_id)
    _assert_can_grant(actor_role, inv.role)
    org = await _get_org_row(db, org_id)
    raw, token_hash = _new_token()
    now = _now()
    inv.token_hash = token_hash
    inv.expires_at = now + INVITATION_TTL
    inv.last_sent_at = now
    inv.send_count = (inv.send_count or 0) + 1
    await db.flush()
    await record_audit(
        db,
        actor_user_id=actor["user_id"],
        org_id=org_id,
        action="invitation.resent",
        target_type="team_invitation",
        target_id=inv.id,
        metadata={"send_count": inv.send_count},
    )
    sent = await _send_invitation_email(org_name=org.name, email=inv.email, raw_token=raw)
    return _to_invitation_response(inv, email_sent=sent)


# ---------------------------------------------------------------------------
# Invitations -- the invitee's side (looked up by token, across orgs)
# ---------------------------------------------------------------------------


async def _load_by_token(db: AsyncSession, raw_token: str) -> TeamInvitation:
    """The pending, unexpired invitation for ``raw_token``, or an error.

    The invitee is not (yet) in the inviting org, so this one lookup crosses
    the tenant boundary deliberately; it is keyed by a 256-bit secret.
    """
    with tenant_bypass("team invitation lookup by token hash"):
        inv = (
            await db.execute(
                select(TeamInvitation).where(TeamInvitation.token_hash == hash_invitation_token(raw_token))
            )
        ).scalar_one_or_none()
    if inv is None or inv.status != "pending":
        raise AppException(status_code=404, code="INVITATION_NOT_FOUND", message="This invitation is not valid")
    if _invitation_status(inv) == "expired":
        raise AppException(status_code=410, code="INVITATION_EXPIRED", message="This invitation has expired")
    return inv


async def _account_for(db: AsyncSession, email: str) -> User | None:
    return (await db.execute(select(User).where(func.lower(User.email) == email.lower()))).scalars().first()


async def preview_invitation(db: AsyncSession, raw_token: str) -> InvitationPreviewResponse:
    """What the accept page shows: org, address, role, and whether to sign in or register."""
    inv = await _load_by_token(db, raw_token)
    org = await _get_org_row(db, inv.org_id)
    return InvitationPreviewResponse(
        org_name=org.name,
        email=inv.email,
        role=inv.role,  # type: ignore[arg-type]
        expires_at=_aware(inv.expires_at),
        account_exists=await _account_for(db, inv.email) is not None,
    )


async def _mark_accepted(db: AsyncSession, inv: TeamInvitation, user_id: UUID) -> None:
    inv.status = "accepted"
    inv.accepted_at = _now()
    inv.accepted_by = user_id
    await db.flush()
    await record_audit(
        db,
        actor_user_id=user_id,
        org_id=inv.org_id,
        action="invitation.accepted",
        target_type="team_invitation",
        target_id=inv.id,
        metadata={"role": inv.role},
    )


async def accept_invitation_existing(db: AsyncSession, raw_token: str, current_user: dict[str, Any]) -> dict[str, Any]:
    """The signed-in user accepts: they move into the inviting org with the role."""
    inv = await _load_by_token(db, raw_token)
    user = (await db.execute(select(User).where(User.id == current_user["user_id"]))).scalar_one_or_none()
    if user is None:
        raise AppException(status_code=401, code="UNAUTHORIZED", message="User not found")
    if user.email.lower() != inv.email:
        raise _forbidden("INVITATION_EMAIL_MISMATCH", "This invitation was sent to a different email address")
    if user.org_id == inv.org_id:
        raise AppException(status_code=409, code="ALREADY_MEMBER", message="You are already a member")

    old_org_id = user.org_id
    if (
        _role_value(user.role) == "owner"
        and await _owner_count(db, old_org_id, excluding=user.id) == 0
        and await _other_member_count(db, old_org_id, user.id) > 0
    ):
        raise AppException(
            status_code=409,
            code="LAST_OWNER",
            message="You are the last owner of your current organization; hand it over before leaving",
        )

    user.org_id = inv.org_id
    user.role = UserRole(inv.role)
    await db.flush()
    sessions_revoked, keys_revoked = await _revoke_member_access(db, org_id=old_org_id, user_id=user.id)
    with tenant_bypass("accepting a team invitation of another org"):
        await _mark_accepted(db, inv, user.id)
    await record_audit(
        db,
        actor_user_id=user.id,
        org_id=old_org_id,
        action="member.left",
        target_type="user",
        target_id=user.id,
        metadata={
            "joined_org_id": inv.org_id,
            "sessions_revoked": sessions_revoked,
            "api_keys_revoked": keys_revoked,
        },
    )
    return {"org_id": inv.org_id, "role": inv.role, "reauth_required": True}


async def accept_invitation_new(
    db: AsyncSession,
    raw_token: str,
    *,
    name: str,
    password: str,
    user_agent: str | None = None,
    ip_address: str | None = None,
) -> dict[str, Any]:
    """A new person accepts: create their account in the org, then sign them in."""
    from app.modules.auth import service as auth_service

    inv = await _load_by_token(db, raw_token)
    if await _account_for(db, inv.email) is not None:
        raise AppException(
            status_code=409,
            code="ACCOUNT_EXISTS",
            message="An account with this email already exists; sign in to accept the invitation",
        )
    now = _now()
    user = User(
        id=uuid4(),
        org_id=inv.org_id,
        email=inv.email,
        name=name,
        password_hash=hash_password(password),
        role=UserRole(inv.role),
        is_active=True,
        # The token reached this address, which is what verification proves.
        email_verified=True,
        email_verified_at=now,
    )
    db.add(user)
    await db.flush()
    with tenant_bypass("accepting a team invitation as a new account"):
        await _mark_accepted(db, inv, user.id)

    # Sign in through the auth module, so the session and tokens are exactly
    # what a normal login produces.
    result = await auth_service.authenticate(
        db, email=inv.email, password=password, user_agent=user_agent, ip_address=ip_address
    )
    tokens = result["tokens"]
    return {"user": result["user"], "tokens": tokens.model_dump() if hasattr(tokens, "model_dump") else tokens}
