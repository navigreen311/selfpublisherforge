#!/usr/bin/env python3
"""Provisioning commands for operators: organisations and platform admins.

Usage (from ``backend/``, with DATABASE_URL pointing at the target database)::

    python -m scripts.provision create-org --name "Acme Press" --slug acme-press \\
        --owner-email owner@acme.example --owner-name "Ada Owner" [--plan pro] [--password-stdin]
    python -m scripts.provision grant-admin --email ops@example.com
    python -m scripts.provision revoke-admin --email ops@example.com
    python -m scripts.provision list-admins

Every command is idempotent: running it again with the same arguments changes
nothing and says so. Each change is written to the platform audit log
(``record_audit``) in the same transaction, with no actor (the operator ran a
script, not a request).

Credentials: nothing secret is stored in this file or taken on the command
line (where it would land in shell history and the process list). A new
owner gets either the password piped on stdin (``--password-stdin``) or, by
default, an unusable random password plus a one-time password-reset link that
is printed once for the operator to hand over. The link expires after
``--reset-hours`` (72 by default) and only its SHA-256 hash is stored.

These commands touch ``organizations`` and ``users`` directly. Loading an
Organization also loads its tenant-table relationships, so each command runs
inside ``tenant_bypass(reason=...)``, which the tenant guard logs.

In a deployed environment run them as a one-off ECS task from the API task
definition (docs/deploy.md, "Provisioning").
"""

from __future__ import annotations

import argparse
import asyncio
import re
import secrets
import sys
import uuid
from dataclasses import dataclass, field
from pathlib import Path
from typing import TextIO

sys.path.insert(0, str(Path(__file__).parent.parent))

from sqlalchemy import func, select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.security import hash_password
from app.core.tenant import tenant_bypass
from app.models.organization import Organization, PlanTier
from app.models.user import User, UserRole
from app.modules.auth.utils import generate_token, generate_token_hash, token_expiry

SLUG_RE = re.compile(r"^[a-z0-9]+(?:-[a-z0-9]+)*$")
EMAIL_RE = re.compile(r"^[^@\s]{1,64}@[^@\s]{1,255}$")
MIN_PASSWORD_LENGTH = 12
_AUDIT_SOURCE = {"via": "scripts.provision"}


class ProvisioningError(Exception):
    """A provisioning request that cannot be applied as asked."""


@dataclass
class OrgProvisionResult:
    org_id: uuid.UUID
    owner_id: uuid.UUID
    org_created: bool = False
    owner_created: bool = False
    owner_promoted: bool = False
    # The raw one-time reset token, only when one was issued by this call.
    reset_token: str | None = None
    notes: list[str] = field(default_factory=list)

    @property
    def changed(self) -> bool:
        return self.org_created or self.owner_created or self.owner_promoted


@dataclass
class AdminChangeResult:
    user_id: uuid.UUID
    email: str
    is_platform_admin: bool
    changed: bool


def _normalise_email(email: str) -> str:
    value = email.strip().lower()
    if not EMAIL_RE.match(value):
        raise ProvisioningError(f"not an email address: {email!r}")
    return value


async def _find_user(db: AsyncSession, email: str) -> User | None:
    result = await db.execute(select(User).where(func.lower(User.email) == email))
    return result.scalar_one_or_none()


async def create_org_with_owner(
    db: AsyncSession,
    *,
    org_name: str,
    org_slug: str,
    owner_email: str,
    owner_name: str,
    plan_tier: PlanTier | None = None,
    password: str | None = None,
    reset_token_hours: int = 72,
) -> OrgProvisionResult:
    """Ensure organisation ``org_slug`` exists and ``owner_email`` is its owner.

    Creates what is missing and changes nothing that already matches. Refuses
    (``ProvisioningError``) when the request conflicts with existing data: the
    email belongs to a user of another organisation (a user belongs to exactly
    one), the organisation or user is deleted, or the user is deactivated.

    Flushes; the caller commits.
    """
    org_name = org_name.strip()
    owner_name = owner_name.strip()
    if not org_name:
        raise ProvisioningError("organisation name is empty")
    if not owner_name:
        raise ProvisioningError("owner name is empty")
    if not SLUG_RE.match(org_slug) or len(org_slug) > 255:
        raise ProvisioningError(f"slug must be lowercase letters, digits and single hyphens: {org_slug!r}")
    email = _normalise_email(owner_email)
    if password is not None and len(password) < MIN_PASSWORD_LENGTH:
        raise ProvisioningError(f"password must be at least {MIN_PASSWORD_LENGTH} characters")
    if reset_token_hours < 1:
        raise ProvisioningError("reset token lifetime must be at least one hour")

    with tenant_bypass(reason="scripts.provision create-org"):
        org = (await db.execute(select(Organization).where(Organization.slug == org_slug))).scalar_one_or_none()
        user = await _find_user(db, email)

        if org is not None and org.deleted_at is not None:
            raise ProvisioningError(f"organisation {org_slug!r} exists but is deleted; restore it deliberately")
        if user is not None:
            if user.deleted_at is not None:
                raise ProvisioningError(f"user {email} exists but is deleted")
            if org is None or user.org_id != org.id:
                raise ProvisioningError(
                    f"user {email} already belongs to another organisation ({user.org_id}); "
                    "a user belongs to exactly one organisation"
                )
            if not user.is_active:
                raise ProvisioningError(f"user {email} is deactivated; reactivate them deliberately")

        notes: list[str] = []
        org_created = False
        if org is None:
            org = Organization(
                id=uuid.uuid4(),
                name=org_name,
                slug=org_slug,
                plan_tier=plan_tier or PlanTier.FREE,
            )
            db.add(org)
            await db.flush()
            org_created = True
            await record_audit(
                db,
                actor_user_id=None,
                org_id=org.id,
                action="provision.org_created",
                target_type="organization",
                target_id=org.id,
                metadata={**_AUDIT_SOURCE, "slug": org_slug, "plan_tier": org.plan_tier.value},
            )
        else:
            if org.name != org_name:
                notes.append(f"organisation {org_slug!r} exists as {org.name!r}; name left unchanged")
            if plan_tier is not None and org.plan_tier != plan_tier:
                notes.append(
                    f"organisation {org_slug!r} is on plan {org.plan_tier.value!r}; "
                    "plan left unchanged (billing owns plan changes)"
                )

        result = OrgProvisionResult(org_id=org.id, owner_id=uuid.uuid4(), org_created=org_created, notes=notes)

        if user is None:
            user = User(
                id=result.owner_id,
                org_id=org.id,
                email=email,
                name=owner_name,
                role=UserRole.OWNER,
                is_active=True,
                # No usable password unless one was piped in: the random value
                # is hashed and discarded, so nobody knows it.
                password_hash=hash_password(password if password is not None else secrets.token_urlsafe(32)),
            )
            if password is None:
                raw = generate_token()
                user.password_reset_token = generate_token_hash(raw)
                user.password_reset_expires = token_expiry(hours=reset_token_hours)
                result.reset_token = raw
            db.add(user)
            await db.flush()
            result.owner_created = True
            await record_audit(
                db,
                actor_user_id=None,
                org_id=org.id,
                action="provision.owner_created",
                target_type="user",
                target_id=user.id,
                metadata={**_AUDIT_SOURCE, "role": UserRole.OWNER.value},
            )
        else:
            result.owner_id = user.id
            if user.role != UserRole.OWNER:
                previous = user.role.value if isinstance(user.role, UserRole) else str(user.role)
                user.role = UserRole.OWNER
                await db.flush()
                result.owner_promoted = True
                await record_audit(
                    db,
                    actor_user_id=None,
                    org_id=org.id,
                    action="provision.owner_promoted",
                    target_type="user",
                    target_id=user.id,
                    metadata={**_AUDIT_SOURCE, "from_role": previous, "to_role": UserRole.OWNER.value},
                )
            if password is not None:
                notes.append(f"user {email} already exists; password left unchanged")

    return result


async def set_platform_admin(db: AsyncSession, *, email: str, grant: bool) -> AdminChangeResult:
    """Grant or revoke ``users.is_platform_admin``. Idempotent; flushes.

    The bit is read from the database on every /admin request
    (``require_platform_admin``), so a revoke takes effect on the user's next
    request, not when their token expires.
    """
    normalised = _normalise_email(email)
    with tenant_bypass(reason="scripts.provision platform-admin"):
        user = await _find_user(db, normalised)
        if user is None or user.deleted_at is not None:
            raise ProvisioningError(f"no user with email {normalised}")
        if grant and not user.is_active:
            raise ProvisioningError(f"user {normalised} is deactivated; refusing to make them a platform admin")

        changed = bool(user.is_platform_admin) != grant
        if changed:
            user.is_platform_admin = grant
            await db.flush()
            await record_audit(
                db,
                actor_user_id=None,
                org_id=user.org_id,
                action="platform_admin.granted" if grant else "platform_admin.revoked",
                target_type="user",
                target_id=user.id,
                metadata=dict(_AUDIT_SOURCE),
            )
        return AdminChangeResult(user_id=user.id, email=user.email, is_platform_admin=grant, changed=changed)


async def list_platform_admins(db: AsyncSession) -> list[str]:
    """Emails of every non-deleted platform admin, sorted."""
    with tenant_bypass(reason="scripts.provision list-admins"):
        rows = await db.execute(
            select(User.email).where(User.is_platform_admin.is_(True), User.deleted_at.is_(None)).order_by(User.email)
        )
        return list(rows.scalars().all())


# ---------------------------------------------------------------------------
# Command line
# ---------------------------------------------------------------------------


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="python -m scripts.provision", description=__doc__.split("\n\n")[0])
    sub = parser.add_subparsers(dest="command", required=True)

    org = sub.add_parser("create-org", help="create an organisation with an owner (idempotent)")
    org.add_argument("--name", required=True, help="organisation display name")
    org.add_argument("--slug", required=True, help="unique slug, e.g. acme-press")
    org.add_argument("--owner-email", required=True)
    org.add_argument("--owner-name", required=True)
    org.add_argument("--plan", choices=[t.value for t in PlanTier], help="plan tier for a NEW organisation")
    org.add_argument(
        "--password-stdin",
        action="store_true",
        help="read the new owner's password from stdin instead of issuing a reset link",
    )
    org.add_argument("--reset-hours", type=int, default=72, help="lifetime of the reset link (default 72)")

    for name, verb in (("grant-admin", "grant"), ("revoke-admin", "revoke")):
        p = sub.add_parser(name, help=f"{verb} platform administrator rights (idempotent)")
        p.add_argument("--email", required=True)

    sub.add_parser("list-admins", help="list platform administrators")
    return parser


def _read_password(stream: TextIO) -> str:
    value = stream.readline().rstrip("\r\n")
    if not value:
        raise ProvisioningError("--password-stdin given but stdin was empty")
    return value


async def run(args: argparse.Namespace, db: AsyncSession, *, stdin: TextIO, out: TextIO) -> int:
    """Execute one parsed command against ``db``; commits on success."""
    if args.command == "create-org":
        password = _read_password(stdin) if args.password_stdin else None
        res = await create_org_with_owner(
            db,
            org_name=args.name,
            org_slug=args.slug,
            owner_email=args.owner_email,
            owner_name=args.owner_name,
            plan_tier=PlanTier(args.plan) if args.plan else None,
            password=password,
            reset_token_hours=args.reset_hours,
        )
        await db.commit()
        print(f"organisation {args.slug}: {'created' if res.org_created else 'exists'} (id {res.org_id})", file=out)
        owner_state = (
            "created" if res.owner_created else ("promoted to owner" if res.owner_promoted else "already owner")
        )
        print(f"owner {args.owner_email.strip().lower()}: {owner_state} (id {res.owner_id})", file=out)
        for note in res.notes:
            print(f"note: {note}", file=out)
        if res.reset_token is not None:
            from app.config import get_settings

            url = f"{get_settings().FRONTEND_URL}/reset-password?token={res.reset_token}"
            print(
                f"one-time password link for the owner (expires in {args.reset_hours} h; "
                f"give it to them privately, it is not shown again):\n  {url}",
                file=out,
            )
        if not res.changed:
            print("nothing changed", file=out)
        return 0

    if args.command in ("grant-admin", "revoke-admin"):
        grant = args.command == "grant-admin"
        admin = await set_platform_admin(db, email=args.email, grant=grant)
        await db.commit()
        state = "is now" if admin.changed else "already"
        role = "a platform admin" if grant else "not a platform admin"
        print(f"{admin.email} {state} {role}", file=out)
        if not grant:
            remaining = await list_platform_admins(db)
            if not remaining:
                print("warning: no platform admins remain", file=out)
        return 0

    if args.command == "list-admins":
        admins = await list_platform_admins(db)
        for email in admins:
            print(email, file=out)
        if not admins:
            print("(no platform admins)", file=out)
        return 0

    raise ProvisioningError(f"unknown command {args.command!r}")  # argparse prevents this


async def _main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    from app.database import async_session, engine

    try:
        async with async_session() as db:
            try:
                return await run(args, db, stdin=sys.stdin, out=sys.stdout)
            except ProvisioningError as exc:
                await db.rollback()
                print(f"error: {exc}", file=sys.stderr)
                return 1
    finally:
        await engine.dispose()


if __name__ == "__main__":
    raise SystemExit(asyncio.run(_main()))
