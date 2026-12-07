"""API keys: the one implementation (P-01, T-046).

A key looks like ``spf_<43 url-safe chars>``. Only its SHA-256 is stored
(``api_keys.key_hash``, unique), so a presented key is found with one indexed
lookup. A bcrypt hash cannot be looked up by value, which is why the keys the
settings page used to mint could never authenticate anything.

A key belongs to one organization and one user (``created_by``, the owner).
It authenticates as that user, in that organization:

* the role is the owner's **current** role, read on every request, then
  capped by the key's scopes (below), so a key can never do more than its
  owner can, and demoting the owner demotes the key;
* the key stops working when it is revoked, when it expires, when the owner
  is deactivated or deleted, or when the owner no longer belongs to the key's
  organization.

Scopes cap the role:

==========  ==========================================
scope       highest role the key may act with
==========  ==========================================
``read``    viewer
``write``   editor
``admin``   the owner's own role
==========  ==========================================

The highest scope present wins; a key with no recognised scope is ``read``.

How a client sends one: ``Authorization: Bearer spf_...`` — the same header
a JWT uses. ``get_current_user`` tells them apart by the ``spf_`` prefix.
"""

from __future__ import annotations

import hashlib
import secrets
from collections.abc import Iterable
from datetime import UTC, datetime, timedelta
from typing import Any
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.core.exceptions import AppException
from app.core.tenant import tenant_bypass
from app.models.user import ApiKey, User, UserRole

API_KEY_PREFIX = "spf_"
# How much of the key is kept in clear for display ("spf_AbCdEfGh").
_DISPLAY_PREFIX_LEN = 12
# last_used_at is written at most this often per key, not on every request.
_LAST_USED_RESOLUTION = timedelta(minutes=1)

_ROLE_LEVEL: dict[str, int] = {"viewer": 20, "writer": 40, "editor": 60, "admin": 80, "owner": 100}
_SCOPE_CAP: dict[str, str | None] = {"read": "viewer", "write": "editor", "admin": None}
_SCOPE_ORDER = ("admin", "write", "read")
KNOWN_SCOPES = frozenset(_SCOPE_CAP)


class ApiKeyAuthError(Exception):
    """A presented API key does not authenticate. ``str(exc)`` is safe to show."""


def hash_api_key(raw_key: str) -> str:
    """The lookup hash stored in ``api_keys.key_hash``."""
    return hashlib.sha256(raw_key.encode("utf-8")).hexdigest()


def looks_like_api_key(token: str) -> bool:
    return token.startswith(API_KEY_PREFIX)


def generate_api_key() -> tuple[str, str, str]:
    """Return ``(raw_key, display_prefix, key_hash)`` for a new key."""
    raw = f"{API_KEY_PREFIX}{secrets.token_urlsafe(32)}"
    return raw, raw[:_DISPLAY_PREFIX_LEN], hash_api_key(raw)


def normalise_scopes(scopes: Iterable[str] | None) -> list[str]:
    """Known scopes only, de-duplicated, in a stable order; ``["read"]`` if none."""
    wanted = {str(s).strip().lower() for s in (scopes or [])}
    kept = [s for s in ("read", "write", "admin") if s in wanted]
    return kept or ["read"]


def effective_role(owner_role: str, scopes: Iterable[str] | None) -> str:
    """The owner's role, capped by the key's highest scope."""
    present = set(normalise_scopes(scopes))
    top = next(s for s in _SCOPE_ORDER if s in present)
    cap = _SCOPE_CAP[top]
    if cap is None or _ROLE_LEVEL.get(owner_role, 0) <= _ROLE_LEVEL[cap]:
        return owner_role
    return cap


def _role_value(role: Any) -> str:
    if role is None:
        return "viewer"
    return role.value if isinstance(role, UserRole) else str(role)


def _as_list(scopes: Any) -> list[str]:
    if scopes is None:
        return ["read"]
    if isinstance(scopes, str):
        import json

        try:
            parsed = json.loads(scopes)
        except ValueError:
            parsed = [scopes]
        return [str(s) for s in parsed] if isinstance(parsed, list) else [str(parsed)]
    return [str(s) for s in scopes]


def _aware(value: datetime | None) -> datetime | None:
    """SQLite hands back naive datetimes; every timestamp here is UTC."""
    if value is None or value.tzinfo is not None:
        return value
    return value.replace(tzinfo=UTC)


def serialize(key: ApiKey) -> dict[str, Any]:
    """Metadata for listing. Never includes the secret."""
    scopes = normalise_scopes(_as_list(key.scopes))
    return {
        "id": key.id,
        "name": key.name,
        "prefix": key.prefix,
        "scopes": scopes,
        "created_by": key.created_by,
        "created_at": _aware(key.created_at),
        "expires_at": _aware(key.expires_at),
        "last_used_at": _aware(key.last_used_at),
        "is_active": bool(key.is_active) and key.deleted_at is None,
    }


# ─── Management ──────────────────────────────────────────────────────────────


async def create_api_key(
    db: AsyncSession,
    *,
    org_id: UUID,
    owner_user_id: UUID,
    name: str,
    scopes: Iterable[str] | None = None,
    expires_in_days: int | None = None,
    ip: str | None = None,
) -> dict[str, Any]:
    """Mint a key for ``owner_user_id`` in ``org_id``; the raw key is returned once."""
    raw, prefix, key_hash = generate_api_key()
    expires_at = datetime.now(UTC) + timedelta(days=expires_in_days) if expires_in_days else None
    key = ApiKey(
        org_id=org_id,
        created_by=owner_user_id,
        user_id=owner_user_id,
        key_hash=key_hash,
        prefix=prefix,
        name=name,
        scopes=normalise_scopes(scopes),
        is_active=True,
        expires_at=expires_at,
    )
    db.add(key)
    await db.flush()
    await db.refresh(key)
    await record_audit(
        db,
        actor_user_id=owner_user_id,
        org_id=org_id,
        action="api_key.created",
        target_type="api_key",
        target_id=key.id,
        metadata={"name": name, "prefix": prefix, "scopes": key.scopes, "expires_at": expires_at},
        ip=ip,
    )
    return {**serialize(key), "key": raw}


async def list_api_keys(db: AsyncSession, org_id: UUID) -> list[dict[str, Any]]:
    """Live (not revoked) keys of the organization, newest first."""
    result = await db.execute(
        select(ApiKey)
        .where(ApiKey.org_id == org_id, ApiKey.deleted_at.is_(None), ApiKey.is_active.is_(True))
        .order_by(ApiKey.created_at.desc())
    )
    return [serialize(k) for k in result.scalars().all()]


async def _get_live_key(db: AsyncSession, org_id: UUID, key_id: UUID) -> ApiKey:
    result = await db.execute(
        select(ApiKey).where(
            ApiKey.id == key_id,
            ApiKey.org_id == org_id,
            ApiKey.deleted_at.is_(None),
            ApiKey.is_active.is_(True),
        )
    )
    key = result.scalar_one_or_none()
    if key is None:
        raise AppException(status_code=404, code="API_KEY_NOT_FOUND", message="API key not found")
    return key


async def revoke_api_key(
    db: AsyncSession, *, org_id: UUID, key_id: UUID, actor_user_id: UUID, ip: str | None = None
) -> None:
    """Revoke a key of ``org_id``. 404 for another org's key or an already revoked one."""
    key = await _get_live_key(db, org_id, key_id)
    key.is_active = False
    key.deleted_at = datetime.now(UTC)
    await db.flush()
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="api_key.revoked",
        target_type="api_key",
        target_id=key.id,
        metadata={"prefix": key.prefix},
        ip=ip,
    )


async def regenerate_api_key(
    db: AsyncSession, *, org_id: UUID, key_id: UUID, actor_user_id: UUID, ip: str | None = None
) -> dict[str, Any]:
    """Replace a key's secret; the old secret stops working at once."""
    key = await _get_live_key(db, org_id, key_id)
    raw, prefix, key_hash = generate_api_key()
    old_prefix = key.prefix
    key.key_hash = key_hash
    key.prefix = prefix
    key.last_used_at = None
    await db.flush()
    await db.refresh(key)
    await record_audit(
        db,
        actor_user_id=actor_user_id,
        org_id=org_id,
        action="api_key.regenerated",
        target_type="api_key",
        target_id=key.id,
        metadata={"old_prefix": old_prefix, "prefix": prefix},
        ip=ip,
    )
    return {**serialize(key), "key": raw}


# ─── Authentication ──────────────────────────────────────────────────────────


async def authenticate_api_key(db: AsyncSession, raw_key: str) -> dict[str, Any]:
    """Resolve a presented key to the principal ``get_current_user`` returns.

    Raises ``ApiKeyAuthError`` when the key does not authenticate. The
    messages do not distinguish "no such key" from "revoked".
    """
    if not looks_like_api_key(raw_key) or len(raw_key) > 200:
        raise ApiKeyAuthError("Invalid API key")

    # The key is how we learn the org: there is no org context yet. ApiKey is
    # a tenant table (Q-01), so the lookup by hash crosses orgs explicitly.
    with tenant_bypass("api key auth: resolve a presented key to its org"):
        row = (
            await db.execute(
                select(ApiKey, User.org_id, User.role, User.is_active, User.deleted_at)
                .join(User, User.id == ApiKey.created_by)
                .where(ApiKey.key_hash == hash_api_key(raw_key))
            )
        ).first()
    if row is None:
        raise ApiKeyAuthError("Invalid API key")
    key, owner_org_id, owner_role, owner_active, owner_deleted_at = row

    if not key.is_active or key.deleted_at is not None:
        raise ApiKeyAuthError("Invalid API key")
    now = datetime.now(UTC)
    expires_at = _aware(key.expires_at)
    if expires_at is not None and expires_at <= now:
        raise ApiKeyAuthError("API key has expired")
    if owner_deleted_at is not None or not owner_active:
        raise ApiKeyAuthError("Account is inactive")
    if owner_org_id != key.org_id:
        raise ApiKeyAuthError("Invalid API key")

    last = _aware(key.last_used_at)
    if last is None or now - last >= _LAST_USED_RESOLUTION:
        key.last_used_at = now
        await db.flush()

    return {
        "user_id": key.created_by,
        "org_id": key.org_id,
        "role": effective_role(_role_value(owner_role), _as_list(key.scopes)),
        "session_id": None,
        "api_key_id": key.id,
    }
