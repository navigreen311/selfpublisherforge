"""Personal data export and erasure (T-032).

Everything here acts on exactly one user, named by the caller: routes pass the
authenticated user's own id (never one from the request body or path), and the
Celery tasks pass the ``user_id`` stored on the request row. There is no code
path that takes "some other user" as a parameter.

See ``registry.py`` for what is exported and what erasure does to each table.
"""

from __future__ import annotations

import enum
import hashlib
import hmac
import io
import json
import logging
import secrets
import uuid
import zipfile
from datetime import UTC, date, datetime, time, timedelta
from decimal import Decimal
from typing import Any

from sqlalchemy import delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.audit import record_audit
from app.core.exceptions import AppException
from app.core.security import hash_password, verify_password
from app.core.tenant import tenant_bypass, tenant_context
from app.database import TenantScoped
from app.models.dictation import DictationSession
from app.models.organization import Invitation
from app.models.platform import PlatformAuditLog
from app.models.user import User, UserRole
from app.modules.privacy import storage
from app.modules.privacy.models import (
    KIND_ERASURE,
    KIND_EXPORT,
    STATUS_BLOCKED,
    STATUS_CANCELLED,
    STATUS_COMPLETED,
    STATUS_EXPIRED,
    STATUS_FAILED,
    STATUS_PENDING,
    STATUS_PROCESSING,
    STATUS_READY,
    STATUS_SCHEDULED,
    PrivacyRequest,
)
from app.modules.privacy.registry import (
    INVENTORY,
    NOW,
    TOMBSTONE_DOMAIN,
    TOMBSTONE_NAME,
    USER_CLEARED_FIELDS,
    InventoryEntry,
    describe_inventory,
)
from app.tasks.reliability import TransientTaskError

logger = logging.getLogger(__name__)

# How long an erasure request waits before it runs (cancellable meanwhile).
ERASURE_GRACE_PERIOD = timedelta(days=7)
BUNDLE_FORMAT_VERSION = 1


# ---------------------------------------------------------------------------
# Helpers
# ---------------------------------------------------------------------------


def _now() -> datetime:
    return datetime.now(UTC)


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; treat them as UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def _json_default(value: Any) -> Any:
    if isinstance(value, datetime | date | time):
        return value.isoformat()
    if isinstance(value, uuid.UUID):
        return str(value)
    if isinstance(value, Decimal):
        return str(value)
    if isinstance(value, enum.Enum):
        return value.value
    if isinstance(value, bytes | bytearray):
        return None  # never ship binary blobs (none are registered)
    return str(value)


def tombstone_email(user_id: uuid.UUID) -> str:
    """Deterministic, non-reversible replacement e-mail for an erased user.

    Deterministic so a re-run of the erasure produces the same value (and the
    unique constraint on ``users.email`` holds); keyed with the app secret so
    the tombstone cannot be computed from a guessed id outside the platform.
    """
    key = get_settings().SECRET_KEY.encode("utf-8")
    digest = hmac.new(key, str(user_id).encode("utf-8"), hashlib.sha256).hexdigest()[:24]
    return f"erased-{digest}@{TOMBSTONE_DOMAIN}"


def _not_found() -> AppException:
    return AppException(404, "PRIVACY_REQUEST_NOT_FOUND", "Privacy request not found.")


async def _get_user(db: AsyncSession, user_id: uuid.UUID) -> User:
    user = (await db.execute(select(User).where(User.id == user_id))).scalar_one_or_none()
    if user is None:
        raise AppException(404, "USER_NOT_FOUND", "User not found.")
    return user


async def _own_request(
    db: AsyncSession, *, user_id: uuid.UUID, org_id: uuid.UUID, request_id: uuid.UUID, kind: str
) -> PrivacyRequest:
    """A request of this kind that belongs to this user in this org, or 404."""
    req = (
        await db.execute(
            select(PrivacyRequest).where(
                PrivacyRequest.id == request_id,
                PrivacyRequest.user_id == user_id,
                PrivacyRequest.org_id == org_id,
                PrivacyRequest.kind == kind,
            )
        )
    ).scalar_one_or_none()
    if req is None:
        raise _not_found()
    return req


def _delete_stored(store: storage.ExportStore | None, key: str | None) -> None:
    if not key:
        return
    try:
        (store or storage.get_export_store()).delete(key)
    except Exception:  # storage outage must not block expiry/erasure bookkeeping
        logger.warning("privacy: could not delete stored export %s", key, exc_info=True)


async def _expire_due_exports(
    db: AsyncSession, reqs: list[PrivacyRequest], now: datetime, store: storage.ExportStore | None = None
) -> None:
    for req in reqs:
        expires = _aware(req.expires_at)
        if req.kind == KIND_EXPORT and req.status == STATUS_READY and expires is not None and expires <= now:
            _delete_stored(store, req.storage_key)
            req.status = STATUS_EXPIRED
            req.storage_key = None
    await db.flush()


# ---------------------------------------------------------------------------
# Listing
# ---------------------------------------------------------------------------


async def list_requests(
    db: AsyncSession, *, user_id: uuid.UUID, org_id: uuid.UUID, store: storage.ExportStore | None = None
) -> list[PrivacyRequest]:
    reqs = list(
        (
            await db.execute(
                select(PrivacyRequest)
                .where(PrivacyRequest.user_id == user_id, PrivacyRequest.org_id == org_id)
                .order_by(PrivacyRequest.created_at.desc())
            )
        )
        .scalars()
        .all()
    )
    await _expire_due_exports(db, reqs, _now(), store)
    return reqs


# ---------------------------------------------------------------------------
# Export
# ---------------------------------------------------------------------------


async def create_export_request(
    db: AsyncSession, *, user_id: uuid.UUID, org_id: uuid.UUID, ip: str | None = None
) -> PrivacyRequest:
    active = (
        await db.execute(
            select(PrivacyRequest.id).where(
                PrivacyRequest.user_id == user_id,
                PrivacyRequest.org_id == org_id,
                PrivacyRequest.kind == KIND_EXPORT,
                PrivacyRequest.status.in_([STATUS_PENDING, STATUS_PROCESSING]),
            )
        )
    ).first()
    if active is not None:
        raise AppException(409, "EXPORT_IN_PROGRESS", "An export is already being prepared.")

    req = PrivacyRequest(id=uuid.uuid4(), org_id=org_id, user_id=user_id, kind=KIND_EXPORT, status=STATUS_PENDING)
    db.add(req)
    await db.flush()
    await record_audit(
        db,
        actor_user_id=user_id,
        org_id=org_id,
        action="privacy.export_requested",
        target_type="privacy_request",
        target_id=req.id,
        ip=ip,
    )
    return req


def _serialize_row(row: Any, fields: tuple[str, ...]) -> dict[str, Any]:
    return {f.rstrip("_"): getattr(row, f, None) for f in fields}


async def _rows_for(db: AsyncSession, entry: InventoryEntry, user: User) -> list[Any]:
    model = entry.model
    stmt = select(model).where(getattr(model, entry.user_column) == user.id)
    # Only the user's own organization's rows. TenantModel tables are also
    # filtered by the guard (we run inside tenant_context(user.org_id)). The
    # platform audit log is the exception: every action the person took is
    # data about them, whatever org it was recorded under.
    if hasattr(model, "org_id") and model is not PlatformAuditLog:
        stmt = stmt.where(model.org_id == user.org_id)
    return list((await db.execute(stmt)).scalars().all())


async def build_export_bundle(db: AsyncSession, user: User, *, generated_at: datetime | None = None) -> bytes:
    """A ZIP of the user's personal data: one JSON file per registry section.

    Read-only: issues SELECTs only. Must run inside ``tenant_context(user.org_id)``.
    """
    generated_at = generated_at or _now()
    sections: dict[str, list[dict[str, Any]]] = {}
    for entry in INVENTORY:
        rows = await _rows_for(db, entry, user)
        sections[entry.key] = [_serialize_row(r, entry.export_fields) for r in rows]

    manifest = {
        "format_version": BUNDLE_FORMAT_VERSION,
        "generated_at": generated_at,
        "user_id": user.id,
        "org_id": user.org_id,
        "sections": {k: len(v) for k, v in sections.items()},
        "inventory": describe_inventory(),
        "excluded": "Password hashes, MFA secrets, API key hashes and OAuth/refresh tokens are never exported.",
    }
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", compression=zipfile.ZIP_DEFLATED) as zf:
        zf.writestr("manifest.json", json.dumps(manifest, default=_json_default, indent=2, sort_keys=True))
        for key, rows in sections.items():
            zf.writestr(f"data/{key}.json", json.dumps(rows, default=_json_default, indent=2, sort_keys=True))
    return buf.getvalue()


async def run_export(
    db: AsyncSession,
    request_id: uuid.UUID,
    *,
    store: storage.ExportStore | None = None,
    now: datetime | None = None,
) -> str:
    """Build and store the bundle for one export request. Returns the final status.

    The caller commits. Idempotent: a request that is not pending/processing
    is left alone.
    """
    with tenant_bypass("privacy export: resolve the request's org"):
        req = (await db.execute(select(PrivacyRequest).where(PrivacyRequest.id == request_id))).scalar_one_or_none()
    if req is None or req.kind != KIND_EXPORT:
        return "missing"
    if req.status not in (STATUS_PENDING, STATUS_PROCESSING):
        return req.status

    now = now or _now()
    with tenant_context(req.org_id):
        req.status = STATUS_PROCESSING
        await db.flush()
        try:
            user = await _get_user(db, req.user_id)
            if user.org_id != req.org_id or user.deleted_at is not None:
                raise AppException(409, "USER_UNAVAILABLE", "The account is no longer available.")
            data = await build_export_bundle(db, user, generated_at=now)
            key = storage.export_key(req.org_id, req.user_id, req.id)
            (store or storage.get_export_store()).put(key, data)
        except Exception as exc:
            logger.warning("privacy export %s failed", request_id, exc_info=True)
            req.status = STATUS_FAILED
            req.error = exc.message[:500] if isinstance(exc, AppException) else "The export could not be built."
            await db.flush()
            return STATUS_FAILED

        req.status = STATUS_READY
        req.storage_key = key
        req.file_size = len(data)
        req.completed_at = now
        req.expires_at = now + timedelta(hours=get_settings().PRIVACY_EXPORT_TTL_HOURS)
        req.error = None
        await db.flush()
        await record_audit(
            db,
            actor_user_id=req.user_id,
            org_id=req.org_id,
            action="privacy.export_completed",
            target_type="privacy_request",
            target_id=req.id,
            metadata={"bytes": len(data)},
        )
    return STATUS_READY


async def mark_export_failed(db: AsyncSession, request: PrivacyRequest, reason: str) -> None:
    request.status = STATUS_FAILED
    request.error = reason[:500]
    await db.flush()


async def fetch_export(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    org_id: uuid.UUID,
    request_id: uuid.UUID,
    ip: str | None = None,
    store: storage.ExportStore | None = None,
) -> tuple[bytes, str]:
    """The bundle bytes and a filename, for the owner only; 404 for anyone else."""
    req = await _own_request(db, user_id=user_id, org_id=org_id, request_id=request_id, kind=KIND_EXPORT)
    await _expire_due_exports(db, [req], _now(), store)
    if req.status == STATUS_EXPIRED:
        raise AppException(410, "EXPORT_EXPIRED", "This export has expired. Request a new one.")
    if req.status != STATUS_READY or not req.storage_key:
        raise AppException(409, "EXPORT_NOT_READY", "This export is not ready.")
    data = (store or storage.get_export_store()).get(req.storage_key)
    await record_audit(
        db,
        actor_user_id=user_id,
        org_id=org_id,
        action="privacy.export_downloaded",
        target_type="privacy_request",
        target_id=req.id,
        ip=ip,
    )
    return data, f"selfpublisherforge-data-{req.created_at:%Y%m%d}-{str(req.id)[:8]}.zip"


# ---------------------------------------------------------------------------
# Erasure
# ---------------------------------------------------------------------------


async def is_last_owner_with_members(db: AsyncSession, user: User) -> bool:
    """True if erasing ``user`` would leave members in an org with no owner."""
    if user.role != UserRole.OWNER:
        return False
    live = (User.org_id == user.org_id, User.id != user.id, User.is_active.is_(True), User.deleted_at.is_(None))
    other_owners = (await db.execute(select(func.count()).where(*live, User.role == UserRole.OWNER))).scalar_one()
    if other_owners:
        return False
    other_members = (await db.execute(select(func.count()).where(*live))).scalar_one()
    return bool(other_members)


_LAST_OWNER_MESSAGE = "You are the only owner of an organization that has other members. Transfer ownership first."


async def request_erasure(
    db: AsyncSession,
    *,
    user_id: uuid.UUID,
    org_id: uuid.UUID,
    password: str,
    ip: str | None = None,
    now: datetime | None = None,
) -> PrivacyRequest:
    """Schedule erasure of the caller's own account after the grace period.

    Requires the account password (re-authentication). A wrong password is
    audited and committed before the refusal, so failed attempts leave a trace.
    """
    now = now or _now()
    user = await _get_user(db, user_id)
    if user.org_id != org_id:
        raise AppException(404, "USER_NOT_FOUND", "User not found.")

    try:
        ok = verify_password(password, user.password_hash)
    except ValueError:  # a malformed stored hash is a failed check, not a 500
        ok = False
    if not ok:
        await record_audit(
            db,
            actor_user_id=user_id,
            org_id=org_id,
            action="privacy.erasure_reauth_failed",
            target_type="user",
            target_id=user_id,
            ip=ip,
        )
        await db.commit()
        raise AppException(403, "REAUTH_FAILED", "The password is incorrect.")

    if await is_last_owner_with_members(db, user):
        raise AppException(409, "LAST_OWNER", _LAST_OWNER_MESSAGE)

    existing = (
        await db.execute(
            select(PrivacyRequest.id).where(
                PrivacyRequest.user_id == user_id,
                PrivacyRequest.org_id == org_id,
                PrivacyRequest.kind == KIND_ERASURE,
                PrivacyRequest.status.in_([STATUS_SCHEDULED, STATUS_PROCESSING]),
            )
        )
    ).first()
    if existing is not None:
        raise AppException(409, "ERASURE_ALREADY_SCHEDULED", "An erasure is already scheduled.")

    req = PrivacyRequest(
        id=uuid.uuid4(),
        org_id=org_id,
        user_id=user_id,
        kind=KIND_ERASURE,
        status=STATUS_SCHEDULED,
        scheduled_for=now + ERASURE_GRACE_PERIOD,
    )
    db.add(req)
    await db.flush()
    await record_audit(
        db,
        actor_user_id=user_id,
        org_id=org_id,
        action="privacy.erasure_requested",
        target_type="privacy_request",
        target_id=req.id,
        metadata={"scheduled_for": req.scheduled_for},
        ip=ip,
    )
    return req


async def cancel_erasure(
    db: AsyncSession, *, user_id: uuid.UUID, org_id: uuid.UUID, request_id: uuid.UUID, ip: str | None = None
) -> PrivacyRequest:
    req = await _own_request(db, user_id=user_id, org_id=org_id, request_id=request_id, kind=KIND_ERASURE)
    if req.status != STATUS_SCHEDULED:
        raise AppException(409, "ERASURE_NOT_CANCELLABLE", f"This erasure is {req.status} and cannot be cancelled.")
    req.status = STATUS_CANCELLED
    req.cancelled_at = _now()
    await db.flush()
    await record_audit(
        db,
        actor_user_id=user_id,
        org_id=org_id,
        action="privacy.erasure_cancelled",
        target_type="privacy_request",
        target_id=req.id,
        ip=ip,
    )
    return req


async def due_erasure_ids(db: AsyncSession, *, now: datetime | None = None) -> list[uuid.UUID]:
    """Scheduled erasures whose grace period has ended (all orgs; caller bypasses)."""
    now = now or _now()
    rows = (
        await db.execute(
            select(PrivacyRequest.id, PrivacyRequest.scheduled_for).where(
                PrivacyRequest.kind == KIND_ERASURE, PrivacyRequest.status == STATUS_SCHEDULED
            )
        )
    ).all()
    return [rid for rid, when in rows if (_aware(when) or now) <= now]


async def _apply_entry(db: AsyncSession, entry: InventoryEntry, user: User, now: datetime) -> int:
    model = entry.model
    where = [getattr(model, entry.user_column) == user.id]
    if isinstance(model, type) and issubclass(model, TenantScoped):
        where.append(model.org_id == user.org_id)

    if entry.on_erasure == "delete":
        stmt: Any = delete(model).where(*where)
    elif entry.on_erasure in ("revoke", "anonymise"):
        values = {k: (now if v is NOW else v) for k, v in entry.values.items()}
        stmt = update(model).where(*where).values(**values)
    elif entry.on_erasure == "detach":
        stmt = update(model).where(*where).values({entry.user_column: None})
    else:  # "keep" and "pseudonymise" (handled separately) change nothing here
        return 0
    result = await db.execute(stmt.execution_options(synchronize_session=False))
    return int(getattr(result, "rowcount", 0) or 0)


class ErasureStorageError(TransientTaskError):
    """A recording could not be deleted from storage; the erasure is retried.

    Transient (``app.tasks.reliability``): the erase task retries with
    backoff, and the request stays ``scheduled`` for the next sweep, because
    an erasure that drops the link but leaves the voice in the bucket is not
    an erasure.
    """


async def _erase_dictation_audio(
    db: AsyncSession, user: User, store: storage.ExportStore | None = None
) -> dict[str, int]:
    """Delete the user's dictation recordings from storage (Q-04).

    Runs before the registry's ``anonymise`` entry clears the links. Raises
    :class:`ErasureStorageError` (nothing in the database changed yet) when a
    delete fails. A link that does not point into the platform bucket cannot
    be deleted by us; it is counted as ``unmanaged`` and its link is still
    removed by the registry entry.
    """
    urls = (
        (
            await db.execute(
                select(DictationSession.audio_recording_url).where(
                    DictationSession.user_id == user.id,
                    DictationSession.org_id == user.org_id,
                    DictationSession.audio_recording_url.is_not(None),
                )
            )
        )
        .scalars()
        .all()
    )
    keys: list[str] = []
    unmanaged = 0
    for url in urls:
        key = storage.dictation_audio_key(url)
        if key is None:
            unmanaged += 1
        elif key not in keys:
            keys.append(key)
    if keys:
        target = store or storage.get_export_store()
        for key in keys:
            try:
                target.delete(key)  # S3 DeleteObject is idempotent: a gone object is fine
            except Exception as exc:
                logger.warning("privacy: could not delete a dictation recording; erasure will retry", exc_info=True)
                raise ErasureStorageError("a dictation recording could not be deleted from storage") from exc
    if unmanaged:
        logger.warning("privacy: %d dictation recording link(s) point outside the platform bucket", unmanaged)
    return {"dictation_audio_deleted": len(keys), "dictation_audio_unmanaged": unmanaged}


async def _pseudonymise_user(db: AsyncSession, user: User, now: datetime) -> str:
    original_email = user.email
    user.email = tombstone_email(user.id)
    user.name = TOMBSTONE_NAME
    # A valid bcrypt hash of a secret nobody keeps: verify_password() keeps
    # working (and keeps failing) instead of raising on a malformed hash.
    user.password_hash = hash_password(secrets.token_urlsafe(48))
    for attr, value in USER_CLEARED_FIELDS.items():
        setattr(user, attr, value)
    user.deleted_at = now
    await db.flush()
    return original_email


async def execute_erasure(
    db: AsyncSession,
    request_id: uuid.UUID,
    *,
    now: datetime | None = None,
    store: storage.ExportStore | None = None,
) -> str:
    """Erase the user named on the request, if it is due. Returns the outcome.

    Outcomes: ``completed``, ``blocked`` (last owner, re-checked now),
    ``not_due``, ``missing``, or the request's current status when it is not
    scheduled (cancelled, completed, ...). The caller commits.

    The platform audit log is not touched: no UPDATE or DELETE is issued
    against it, and the only write is the appended ``privacy.erasure_completed``.
    """
    now = now or _now()
    with tenant_bypass("privacy erase: resolve the request's org"):
        req = (await db.execute(select(PrivacyRequest).where(PrivacyRequest.id == request_id))).scalar_one_or_none()
    if req is None or req.kind != KIND_ERASURE:
        return "missing"
    if req.status != STATUS_SCHEDULED:
        return req.status
    scheduled_for = _aware(req.scheduled_for)
    if scheduled_for is not None and scheduled_for > now:
        return "not_due"

    with tenant_context(req.org_id):
        user = await _get_user(db, req.user_id)
        if user.org_id != req.org_id:
            return "missing"

        if await is_last_owner_with_members(db, user):
            req.status = STATUS_BLOCKED
            req.error = _LAST_OWNER_MESSAGE
            await db.flush()
            await record_audit(
                db,
                actor_user_id=user.id,
                org_id=req.org_id,
                action="privacy.erasure_blocked",
                target_type="privacy_request",
                target_id=req.id,
                metadata={"reason": "last_owner"},
            )
            return STATUS_BLOCKED

        # Recordings first: if storage fails, nothing has changed yet.
        audio_counts = await _erase_dictation_audio(db, user, store)

        req.status = STATUS_PROCESSING
        await db.flush()

        counts: dict[str, int] = dict(audio_counts)
        for entry in INVENTORY:
            counts[entry.key] = await _apply_entry(db, entry, user, now)

        original_email = await _pseudonymise_user(db, user, now)
        # Invitations addressed to this person may come from any org, and
        # ``invitations`` is a tenant table (Q-01): cross orgs explicitly.
        with tenant_bypass("privacy erase: invitations addressed to the erased e-mail, in any org"):
            removed = await db.execute(
                delete(Invitation)
                .where(func.lower(Invitation.email) == original_email.lower())
                .execution_options(synchronize_session=False)
            )
        counts["invitations_received"] = int(getattr(removed, "rowcount", 0) or 0)

        # Stored export bundles are personal data too.
        exports = (
            (
                await db.execute(
                    select(PrivacyRequest).where(
                        PrivacyRequest.user_id == user.id,
                        PrivacyRequest.org_id == req.org_id,
                        PrivacyRequest.kind == KIND_EXPORT,
                    )
                )
            )
            .scalars()
            .all()
        )
        for exp in exports:
            _delete_stored(store, exp.storage_key)
            exp.storage_key = None
            if exp.status in (STATUS_READY, STATUS_PENDING, STATUS_PROCESSING):
                exp.status = STATUS_EXPIRED

        req.status = STATUS_COMPLETED
        req.completed_at = now
        await db.flush()
        await record_audit(
            db,
            actor_user_id=user.id,
            org_id=req.org_id,
            action="privacy.erasure_completed",
            target_type="privacy_request",
            target_id=req.id,
            metadata={"rows": counts},
        )
    return STATUS_COMPLETED


__all__ = [
    "ERASURE_GRACE_PERIOD",
    "build_export_bundle",
    "cancel_erasure",
    "create_export_request",
    "due_erasure_ids",
    "execute_erasure",
    "fetch_export",
    "is_last_owner_with_members",
    "list_requests",
    "mark_export_failed",
    "request_erasure",
    "run_export",
    "tombstone_email",
]
