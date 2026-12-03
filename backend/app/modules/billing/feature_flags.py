"""Feature flags: global defaults with per-organization overrides.

Storage is the ``feature_flags`` / ``feature_flag_overrides`` tables
(migration 044). The admin panel (platform administrators only) creates,
updates and deletes flags and overrides through the functions below; any code
asks ``is_feature_enabled(db, key, org_id)``.

Resolution for an org: its override if it has one, else the flag's global
``enabled``. A key with no flag row resolves to the default in
``KNOWN_FLAGS`` (False when not listed), so code can check a flag before an
admin has ever touched it.
"""

from __future__ import annotations

import re
from dataclasses import dataclass
from uuid import UUID

from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import AppException
from app.core.tenant import tenant_bypass, tenant_context
from app.modules.billing.models import FeatureFlag, FeatureFlagOverride

# Flags the code base knows about, with their default when no row exists.
# PUT on one of these keys creates its row on first write; PUT on any other
# key that has no row is a 404 (create it with POST first), so a typo in an
# admin request cannot silently mint a flag nothing reads.
KNOWN_FLAGS: dict[str, tuple[bool, str]] = {
    "ai-generation": (True, "AI content generation across writing, marketing and specialty modules"),
}

_KEY_RE = re.compile(r"^[a-z0-9][a-z0-9._-]{0,99}$")


@dataclass(frozen=True)
class FlagState:
    """A flag as the admin panel shows it."""

    key: str
    enabled: bool
    description: str | None
    overrides: dict[UUID, bool]
    persisted: bool


def validate_key(key: str) -> str:
    if not _KEY_RE.match(key):
        raise AppException(
            status_code=422,
            code="INVALID_FLAG_KEY",
            message="Flag keys are 1-100 chars of lowercase letters, digits, '.', '_' or '-'.",
        )
    return key


async def _get_row(db: AsyncSession, key: str) -> FeatureFlag | None:
    return (await db.execute(select(FeatureFlag).where(FeatureFlag.key == key))).scalar_one_or_none()


async def _require_row(db: AsyncSession, key: str) -> FeatureFlag:
    row = await _get_row(db, key)
    if row is None:
        raise AppException(status_code=404, code="FLAG_NOT_FOUND", message=f"Feature flag '{key}' not found")
    return row


async def _overrides_by_flag(db: AsyncSession, flag_ids: list[UUID]) -> dict[UUID, dict[UUID, bool]]:
    if not flag_ids:
        return {}
    with tenant_bypass("platform admin: list feature flag overrides across organizations"):
        rows = (
            await db.execute(
                select(FeatureFlagOverride.flag_id, FeatureFlagOverride.org_id, FeatureFlagOverride.enabled).where(
                    FeatureFlagOverride.flag_id.in_(flag_ids), FeatureFlagOverride.deleted_at.is_(None)
                )
            )
        ).all()
    out: dict[UUID, dict[UUID, bool]] = {}
    for flag_id, org_id, enabled in rows:
        out.setdefault(flag_id, {})[org_id] = enabled
    return out


async def list_flags(db: AsyncSession) -> list[FlagState]:
    """Every persisted flag plus known flags not yet persisted, sorted by key."""
    rows = list((await db.execute(select(FeatureFlag).order_by(FeatureFlag.key))).scalars().all())
    overrides = await _overrides_by_flag(db, [r.id for r in rows])
    states = {r.key: FlagState(r.key, r.enabled, r.description, overrides.get(r.id, {}), persisted=True) for r in rows}
    for key, (default, description) in KNOWN_FLAGS.items():
        states.setdefault(key, FlagState(key, default, description, {}, persisted=False))
    return [states[k] for k in sorted(states)]


async def get_flag(db: AsyncSession, key: str) -> FlagState:
    row = await _get_row(db, key)
    if row is None:
        if key in KNOWN_FLAGS:
            default, description = KNOWN_FLAGS[key]
            return FlagState(key, default, description, {}, persisted=False)
        raise AppException(status_code=404, code="FLAG_NOT_FOUND", message=f"Feature flag '{key}' not found")
    overrides = await _overrides_by_flag(db, [row.id])
    return FlagState(row.key, row.enabled, row.description, overrides.get(row.id, {}), persisted=True)


async def create_flag(
    db: AsyncSession, key: str, *, enabled: bool, description: str | None, actor_id: UUID | None
) -> FlagState:
    validate_key(key)
    if await _get_row(db, key) is not None:
        raise AppException(status_code=409, code="FLAG_EXISTS", message=f"Feature flag '{key}' already exists")
    db.add(FeatureFlag(key=key, enabled=enabled, description=description, updated_by=actor_id))
    await db.flush()
    return await get_flag(db, key)


async def update_flag(
    db: AsyncSession, key: str, *, enabled: bool, description: str | None, actor_id: UUID | None
) -> FlagState:
    """Set a flag's global value. Known flags get their row on first write; others must exist."""
    row = await _get_row(db, key)
    if row is None:
        if key not in KNOWN_FLAGS:
            raise AppException(status_code=404, code="FLAG_NOT_FOUND", message=f"Feature flag '{key}' not found")
        row = FeatureFlag(key=key, description=KNOWN_FLAGS[key][1])
        db.add(row)
    row.enabled = enabled
    if description is not None:
        row.description = description
    row.updated_by = actor_id
    await db.flush()
    return await get_flag(db, key)


async def delete_flag(db: AsyncSession, key: str) -> None:
    """Delete a flag and (by FK cascade, and explicitly here) its overrides."""
    row = await _require_row(db, key)
    with tenant_bypass("platform admin: delete a feature flag's overrides in every organization"):
        overrides = (
            (await db.execute(select(FeatureFlagOverride).where(FeatureFlagOverride.flag_id == row.id))).scalars().all()
        )
        for override in overrides:
            await db.delete(override)
        await db.flush()
    await db.delete(row)
    await db.flush()


async def set_override(db: AsyncSession, key: str, org_id: UUID, *, enabled: bool, actor_id: UUID | None) -> FlagState:
    """Turn a flag on or off for one organization (creates the flag row for a known key)."""
    row = await _get_row(db, key)
    if row is None:
        if key not in KNOWN_FLAGS:
            raise AppException(status_code=404, code="FLAG_NOT_FOUND", message=f"Feature flag '{key}' not found")
        default, description = KNOWN_FLAGS[key]
        row = FeatureFlag(key=key, enabled=default, description=description, updated_by=actor_id)
        db.add(row)
        await db.flush()
    with tenant_context(org_id):
        override = (
            await db.execute(
                select(FeatureFlagOverride).where(
                    FeatureFlagOverride.flag_id == row.id, FeatureFlagOverride.org_id == org_id
                )
            )
        ).scalar_one_or_none()
        if override is None:
            db.add(FeatureFlagOverride(flag_id=row.id, org_id=org_id, enabled=enabled, updated_by=actor_id))
        else:
            override.enabled = enabled
            override.deleted_at = None
            override.updated_by = actor_id
        await db.flush()
    return await get_flag(db, key)


async def clear_override(db: AsyncSession, key: str, org_id: UUID) -> FlagState:
    """Remove an organization's override (it falls back to the global value)."""
    row = await _require_row(db, key)
    with tenant_context(org_id):
        override = (
            await db.execute(
                select(FeatureFlagOverride).where(
                    FeatureFlagOverride.flag_id == row.id, FeatureFlagOverride.org_id == org_id
                )
            )
        ).scalar_one_or_none()
        if override is None:
            raise AppException(
                status_code=404, code="OVERRIDE_NOT_FOUND", message=f"No override of '{key}' for that organization"
            )
        await db.delete(override)
        await db.flush()
    return await get_flag(db, key)


async def is_feature_enabled(db: AsyncSession, key: str, org_id: UUID | None = None) -> bool:
    """The read helper: is ``key`` on (for ``org_id``, when given)?

    Override for the org, else the flag's global value, else the
    ``KNOWN_FLAGS`` default, else False.
    """
    row = await _get_row(db, key)
    if row is None:
        return KNOWN_FLAGS.get(key, (False, ""))[0]
    if org_id is not None:
        with tenant_context(org_id):
            override = (
                await db.execute(
                    select(FeatureFlagOverride.enabled).where(
                        FeatureFlagOverride.flag_id == row.id,
                        FeatureFlagOverride.org_id == org_id,
                        FeatureFlagOverride.deleted_at.is_(None),
                    )
                )
            ).scalar_one_or_none()
        if override is not None:
            return bool(override)
    return bool(row.enabled)
