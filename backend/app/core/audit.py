"""Platform audit log: ``record_audit`` and ``verify_chain``.

Stable interface for every package (P-00 owns this file; packages call it,
never edit it)::

    from app.core.audit import record_audit

    await record_audit(
        db,
        actor_user_id=current_user["user_id"],
        org_id=current_user["org_id"],
        action="webhook.created",
        target_type="webhook",
        target_id=webhook.id,
        metadata={"url_host": host},
        ip=request.client.host if request.client else None,
    )

The row is added to the caller's session and flushed, so it commits or rolls
back with the caller's transaction: an action that rolls back leaves no audit
row claiming it happened.

Action names are lowercase dotted strings, ``<area>.<verb>``: ``auth.login``,
``auth.logout``, ``session.revoked``, ``member.role_changed``,
``agents.emergency_stop``. Never put secrets, tokens or passwords in
``metadata``; it is stored verbatim and kept forever.

The chain
---------
Rows form one global hash chain ordered by ``seq``. ``record_audit`` takes a
transaction-scoped Postgres advisory lock before reading the previous row, so
concurrent writers queue instead of forking the chain (the lock is released
at commit/rollback). On SQLite (tests) there is one writer and no lock.
"""

from __future__ import annotations

import hashlib
import json
import re
import uuid
from collections.abc import Mapping
from dataclasses import dataclass
from datetime import UTC, datetime
from typing import Any

from sqlalchemy import select, text
from sqlalchemy.ext.asyncio import AsyncSession

from app.models.platform import PlatformAuditLog

# Arbitrary constant: the advisory-lock key that serializes chain appends.
_AUDIT_CHAIN_LOCK_KEY = 0x5350_4641_5544  # "SPFAUD"

_ACTION_RE = re.compile(r"^[a-z0-9_]{1,40}(\.[a-z0-9_]{1,40}){1,3}$")


def _jsonable(value: Mapping[str, Any] | None) -> dict[str, Any]:
    """Normalise metadata to plain JSON types (UUIDs, datetimes -> str)."""
    if not value:
        return {}
    return json.loads(json.dumps(dict(value), default=str, sort_keys=True))  # type: ignore[no-any-return]


def _ts(value: datetime) -> str:
    """Canonical timestamp: UTC, naive, microseconds (survives SQLite and PG)."""
    if value.tzinfo is not None:
        value = value.astimezone(UTC).replace(tzinfo=None)
    return value.isoformat(timespec="microseconds")


def _opt(value: Any) -> str | None:
    return None if value is None else str(value)


def compute_hash(
    *,
    seq: int,
    prev_hash: str | None,
    org_id: Any,
    actor_user_id: Any,
    action: str,
    target_type: str | None,
    target_id: str | None,
    metadata: Mapping[str, Any],
    ip: str | None,
    created_at: datetime,
) -> str:
    canonical = json.dumps(
        {
            "seq": seq,
            "prev_hash": prev_hash,
            "org_id": _opt(org_id),
            "actor_user_id": _opt(actor_user_id),
            "action": action,
            "target_type": target_type,
            "target_id": target_id,
            "metadata": dict(metadata),
            "ip": ip,
            "created_at": _ts(created_at),
        },
        sort_keys=True,
        separators=(",", ":"),
        default=str,
    )
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _row_hash(row: PlatformAuditLog) -> str:
    return compute_hash(
        seq=row.seq,
        prev_hash=row.prev_hash,
        org_id=row.org_id,
        actor_user_id=row.actor_user_id,
        action=row.action,
        target_type=row.target_type,
        target_id=row.target_id,
        metadata=row.metadata_ or {},
        ip=row.ip,
        created_at=row.created_at,
    )


def _dialect_name(db: AsyncSession) -> str:
    try:
        return str(db.get_bind().dialect.name)
    except Exception:  # an unbound/mocked session: no lock to take
        return ""


async def record_audit(
    db: AsyncSession,
    *,
    actor_user_id: uuid.UUID | str | None,
    org_id: uuid.UUID | str | None,
    action: str,
    target_type: str | None = None,
    target_id: uuid.UUID | str | None = None,
    metadata: Mapping[str, Any] | None = None,
    ip: str | None = None,
) -> PlatformAuditLog:
    """Append one row to the platform audit log in the caller's transaction."""
    if not _ACTION_RE.match(action):
        raise ValueError(f"audit action must be a lowercase dotted name like 'auth.login', got {action!r}")

    if _dialect_name(db) == "postgresql":
        await db.execute(text("SELECT pg_advisory_xact_lock(:k)"), {"k": _AUDIT_CHAIN_LOCK_KEY})

    last = (
        await db.execute(
            select(PlatformAuditLog.seq, PlatformAuditLog.hash).order_by(PlatformAuditLog.seq.desc()).limit(1)
        )
    ).first()
    seq = (last.seq + 1) if last else 1
    prev_hash = last.hash if last else None

    org = uuid.UUID(str(org_id)) if org_id is not None else None
    actor = uuid.UUID(str(actor_user_id)) if actor_user_id is not None else None
    meta = _jsonable(metadata)
    target = _opt(target_id)
    created_at = datetime.now(UTC)
    ip_value = ip[:64] if ip else None

    row = PlatformAuditLog(
        seq=seq,
        org_id=org,
        actor_user_id=actor,
        action=action,
        target_type=target_type,
        target_id=target,
        metadata_=meta,
        ip=ip_value,
        created_at=created_at,
        prev_hash=prev_hash,
        hash=compute_hash(
            seq=seq,
            prev_hash=prev_hash,
            org_id=org,
            actor_user_id=actor,
            action=action,
            target_type=target_type,
            target_id=target,
            metadata=meta,
            ip=ip_value,
            created_at=created_at,
        ),
    )
    db.add(row)
    await db.flush()
    return row


@dataclass(frozen=True, slots=True)
class ChainVerification:
    ok: bool
    rows_checked: int
    first_bad_seq: int | None = None
    reason: str | None = None


async def verify_chain(db: AsyncSession) -> ChainVerification:
    """Recompute every hash in ``seq`` order and report the first break."""
    rows = (await db.execute(select(PlatformAuditLog).order_by(PlatformAuditLog.seq))).scalars().all()
    prev: str | None = None
    expected_seq = 1
    for row in rows:
        if row.seq != expected_seq:
            return ChainVerification(False, expected_seq - 1, row.seq, f"gap: expected seq {expected_seq}")
        if row.prev_hash != prev:
            return ChainVerification(False, expected_seq - 1, row.seq, "prev_hash does not match previous row")
        if _row_hash(row) != row.hash:
            return ChainVerification(False, expected_seq - 1, row.seq, "row content does not match its hash")
        prev = row.hash
        expected_seq += 1
    return ChainVerification(True, len(rows))


__all__ = ["ChainVerification", "compute_hash", "record_audit", "verify_chain"]
