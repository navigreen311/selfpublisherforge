"""Settings service: integrations.

Two kinds of integration:

* **platform** -- configured by the operator through environment variables
  (Stripe, SendGrid, S3, the LLM providers). Read-only status, unchanged from
  the P-00 split.
* **organization** -- connected by an org owner/admin with the org's own
  credentials (Amazon PA-API, IngramSpark, Draft2Digital). Stored encrypted in
  ``integration_connections``; never returned to the client.

Other packages that need an org's credentials call
:func:`get_org_credentials` (read-only interface).
"""

from __future__ import annotations

import asyncio
import logging
import uuid
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from datetime import UTC, datetime, timedelta
from typing import Any

from fastapi import HTTPException, status
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.audit import record_audit
from app.modules.settings.integrations.crypto import decrypt_credentials, encrypt_credentials
from app.modules.settings.integrations.models import IntegrationConnection

logger = logging.getLogger(__name__)

TEST_TIMEOUT_SECONDS = 20.0


def get_integrations_status() -> dict:
    """Get configured/not-configured status for each platform integration."""
    from app.config import get_settings

    app_settings = get_settings()

    def _is_set(value: str | None) -> bool:
        if not value:
            return False
        v = str(value).strip()
        return bool(v) and not v.startswith("YOUR_")

    integrations = [
        {
            "id": "stripe",
            "name": "Stripe",
            "category": "payments",
            "description": "Process subscriptions and one-time payments.",
            "configured": _is_set(getattr(app_settings, "STRIPE_SECRET_KEY", None)),
            "docs_url": "https://stripe.com/docs",
        },
        {
            "id": "sendgrid",
            "name": "SendGrid",
            "category": "email",
            "description": "Transactional email delivery.",
            "configured": _is_set(getattr(app_settings, "SENDGRID_API_KEY", None)),
            "docs_url": "https://sendgrid.com/docs",
        },
        {
            "id": "s3",
            "name": "Amazon S3",
            "category": "storage",
            "description": "Object storage for assets and exports.",
            "configured": bool(getattr(app_settings, "S3_BUCKET", None)),
            "docs_url": "https://docs.aws.amazon.com/s3/",
        },
        {
            "id": "openai",
            "name": "OpenAI",
            "category": "ai",
            "description": "GPT-powered writing and generation.",
            "configured": _is_set(getattr(app_settings, "OPENAI_API_KEY", None)),
            "docs_url": "https://platform.openai.com/docs",
        },
        {
            "id": "anthropic",
            "name": "Anthropic Claude",
            "category": "ai",
            "description": "Claude-powered writing and generation.",
            "configured": _is_set(getattr(app_settings, "ANTHROPIC_API_KEY", None)),
            "docs_url": "https://docs.anthropic.com",
        },
    ]
    return {"integrations": integrations}


# ---------------------------------------------------------------------------
# Organization-connectable providers
# ---------------------------------------------------------------------------


@dataclass(frozen=True)
class _Field:
    name: str
    label: str
    secret: bool = True


@dataclass(frozen=True)
class _Provider:
    id: str
    name: str
    category: str
    description: str
    docs_url: str
    fields: tuple[_Field, ...]
    hint_field: str
    tester: Callable[[dict[str, Any]], Awaitable[tuple[bool, str]]] | None = None
    untested_reason: str = ""


async def _test_d2d(creds: dict[str, Any]) -> tuple[bool, str]:
    from app.modules.analytics.d2d_client import D2DClient, D2DError

    try:
        books = await D2DClient(api_key=creds["api_key"]).fetch_book_list()
    except D2DError as exc:
        if exc.status_code in (401, 403):
            return False, f"Draft2Digital rejected the API key (HTTP {exc.status_code})."
        return False, "Could not complete a request to Draft2Digital."
    return True, f"Connected: Draft2Digital returned {len(books)} book(s)."


async def _test_ingram(creds: dict[str, Any]) -> tuple[bool, str]:
    from app.modules.analytics.ingram_client import IngramSparkClient, IngramSparkError

    today = datetime.now(UTC).date()
    try:
        await IngramSparkClient(api_key=creds["api_key"], api_secret=creds["api_secret"]).fetch_sales_summary(
            today - timedelta(days=1), today
        )
    except IngramSparkError as exc:
        if exc.status_code in (401, 403):
            return False, f"IngramSpark rejected the credentials (HTTP {exc.status_code})."
        return False, "Could not complete a request to IngramSpark."
    return True, "Connected: IngramSpark accepted the credentials."


PROVIDERS: dict[str, _Provider] = {
    p.id: p
    for p in (
        _Provider(
            id="amazon_paapi",
            name="Amazon Product Advertising API",
            category="market data",
            description="Live Amazon catalog data for market intelligence.",
            docs_url="https://webservices.amazon.com/paapi5/documentation/",
            fields=(
                _Field("access_key", "Access key"),
                _Field("secret_key", "Secret key"),
                _Field("partner_tag", "Partner tag", secret=False),
            ),
            hint_field="access_key",
            untested_reason=(
                "PA-API has no free verification call (every request is a metered, signed catalog "
                "lookup), so the credentials are not tested here; they are checked on first use."
            ),
        ),
        _Provider(
            id="ingram",
            name="IngramSpark",
            category="distribution",
            description="Print and ebook distribution; royalty and sales import.",
            docs_url="https://www.ingramspark.com/",
            fields=(_Field("api_key", "API key"), _Field("api_secret", "API secret")),
            hint_field="api_key",
            tester=_test_ingram,
        ),
        _Provider(
            id="d2d",
            name="Draft2Digital",
            category="distribution",
            description="Wide ebook distribution; royalty and catalog import.",
            docs_url="https://www.draft2digital.com/",
            fields=(_Field("api_key", "API key"),),
            hint_field="api_key",
            tester=_test_d2d,
        ),
    )
}


def _provider_or_404(provider: str) -> _Provider:
    spec = PROVIDERS.get(provider)
    if spec is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Unknown integration")
    return spec


def _hint(value: str) -> str:
    return value[-4:] if len(value) >= 8 else ""


async def _get_connection(db: AsyncSession, org_id: uuid.UUID, provider: str) -> IntegrationConnection | None:
    return (
        await db.execute(
            select(IntegrationConnection).where(
                IntegrationConnection.org_id == org_id,
                IntegrationConnection.provider == provider,
            )
        )
    ).scalar_one_or_none()


def _org_entry(spec: _Provider, conn: IntegrationConnection | None) -> dict[str, Any]:
    return {
        "id": spec.id,
        "name": spec.name,
        "category": spec.category,
        "description": spec.description,
        "docs_url": spec.docs_url,
        "scope": "organization",
        "configured": conn is not None,
        "connected": conn is not None,
        "hint": conn.hint if conn else None,
        "connected_at": (conn.updated_at or conn.created_at) if conn else None,
        "last_tested_at": conn.last_tested_at if conn else None,
        "last_test_ok": conn.last_test_ok if conn else None,
        "last_test_message": conn.last_test_message if conn else None,
        "test_supported": spec.tester is not None,
        "fields": [{"name": f.name, "label": f.label, "secret": f.secret} for f in spec.fields],
    }


async def list_integrations(db: AsyncSession, org_id: uuid.UUID) -> dict[str, Any]:
    """Platform status plus this organization's connections (no secrets)."""
    platform = [{**item, "scope": "platform"} for item in get_integrations_status()["integrations"]]
    rows = (
        (await db.execute(select(IntegrationConnection).where(IntegrationConnection.org_id == org_id)))
        .scalars()
        .all()
    )
    by_provider = {row.provider: row for row in rows}
    org = [_org_entry(spec, by_provider.get(spec.id)) for spec in PROVIDERS.values()]
    return {"integrations": platform + org}


async def connect(
    db: AsyncSession,
    *,
    org_id: uuid.UUID,
    user_id: uuid.UUID,
    provider: str,
    credentials: dict[str, str],
) -> dict[str, Any]:
    """Create or replace an org's connection. Credentials are stored encrypted."""
    spec = _provider_or_404(provider)
    expected = {f.name for f in spec.fields}
    unknown = sorted(set(credentials) - expected)
    missing = sorted(name for name in expected if not credentials.get(name))
    if unknown or missing:
        detail = []
        if missing:
            detail.append(f"missing: {', '.join(missing)}")
        if unknown:
            detail.append(f"unexpected: {', '.join(unknown)}")
        raise HTTPException(status_code=status.HTTP_422_UNPROCESSABLE_CONTENT, detail="; ".join(detail))

    token = encrypt_credentials({name: credentials[name] for name in sorted(expected)})
    conn = await _get_connection(db, org_id, provider)
    action = "integration.reconnect" if conn else "integration.connect"
    if conn is None:
        conn = IntegrationConnection(org_id=org_id, provider=provider, credentials_encrypted=token)
        db.add(conn)
    else:
        conn.credentials_encrypted = token
        conn.last_tested_at = None
        conn.last_test_ok = None
        conn.last_test_message = None
    conn.hint = _hint(credentials[spec.hint_field])
    conn.connected_by = user_id
    await db.flush()
    await db.refresh(conn)
    await record_audit(
        db,
        actor_user_id=user_id,
        org_id=org_id,
        action=action,
        target_type="integration_connection",
        target_id=conn.id,
        metadata={"provider": provider},
    )
    return _org_entry(spec, conn)


async def disconnect(db: AsyncSession, *, org_id: uuid.UUID, user_id: uuid.UUID, provider: str) -> None:
    """Delete the org's connection and its stored credentials."""
    _provider_or_404(provider)
    conn = await _get_connection(db, org_id, provider)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Integration is not connected")
    conn_id = conn.id
    await db.delete(conn)
    await db.flush()
    await record_audit(
        db,
        actor_user_id=user_id,
        org_id=org_id,
        action="integration.disconnect",
        target_type="integration_connection",
        target_id=conn_id,
        metadata={"provider": provider},
    )


async def run_connection_test(db: AsyncSession, *, org_id: uuid.UUID, provider: str) -> dict[str, Any]:
    """Make one cheap authenticated call to the provider, where one exists."""
    spec = _provider_or_404(provider)
    conn = await _get_connection(db, org_id, provider)
    if conn is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Integration is not connected")
    if spec.tester is None:
        return {"provider": provider, "supported": False, "ok": None, "message": spec.untested_reason}

    creds = decrypt_credentials(conn.credentials_encrypted)
    try:
        ok, message = await asyncio.wait_for(spec.tester(creds), timeout=TEST_TIMEOUT_SECONDS)
    except TimeoutError:
        ok, message = False, f"No answer from {spec.name} within {int(TEST_TIMEOUT_SECONDS)} seconds."
    except Exception:  # a test must report, never 500 with provider internals
        logger.warning("integration test for %s failed unexpectedly", provider, exc_info=True)
        ok, message = False, f"Could not complete a request to {spec.name}."

    now = datetime.now(UTC)
    conn.last_tested_at = now
    conn.last_test_ok = ok
    conn.last_test_message = message[:255]
    await db.flush()
    return {"provider": provider, "supported": True, "ok": ok, "message": message, "tested_at": now}


async def get_org_credentials(db: AsyncSession, org_id: uuid.UUID, provider: str) -> dict[str, Any] | None:
    """Decrypted credentials for server-side use by other modules; ``None`` if not connected.

    Never return the result of this function from a route.
    """
    conn = await _get_connection(db, org_id, provider)
    return decrypt_credentials(conn.credentials_encrypted) if conn else None


__all__ = [
    "PROVIDERS",
    "connect",
    "disconnect",
    "get_integrations_status",
    "get_org_credentials",
    "list_integrations",
    "run_connection_test",
]
