"""Settings API: integrations routes (mounted under /api/v1/settings by the aggregator).

Status is readable by every writing role; connecting, disconnecting and testing
an organization's credentials is owner/admin only, and only from an interactive
session (an API key cannot install or read out other credentials).
"""

from fastapi import APIRouter, Depends, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role, require_session_role
from app.database import get_db
from app.modules.settings.integrations import service
from app.modules.settings.integrations.schemas import (
    ConnectRequest,
    IntegrationOut,
    IntegrationsStatusOut,
    TestConnectionOut,
)

router = APIRouter()

# D-3 role vocabulary; module-local on purpose (no shared constants file).
WRITE_ROLES = ("owner", "admin", "editor", "writer")
MANAGE_ROLES = ("owner", "admin")


@router.get("/integrations/status", response_model=IntegrationsStatusOut)
async def get_integrations_status(
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Platform integration status plus this organization's connections (never secrets)."""
    return await service.list_integrations(db, current_user["org_id"])


@router.put("/integrations/{provider}", response_model=IntegrationOut)
async def connect_integration(
    provider: str,
    body: ConnectRequest,
    current_user: dict = Depends(require_session_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Connect (or replace) the organization's credentials for ``provider``."""
    return await service.connect(
        db,
        org_id=current_user["org_id"],
        user_id=current_user["user_id"],
        provider=provider,
        credentials=body.credentials,
    )


@router.delete("/integrations/{provider}", status_code=status.HTTP_204_NO_CONTENT)
async def disconnect_integration(
    provider: str,
    current_user: dict = Depends(require_session_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Disconnect ``provider`` and delete its stored credentials."""
    await service.disconnect(db, org_id=current_user["org_id"], user_id=current_user["user_id"], provider=provider)
    return Response(status_code=status.HTTP_204_NO_CONTENT)


@router.post("/integrations/{provider}/test", response_model=TestConnectionOut)
async def test_integration(
    provider: str,
    current_user: dict = Depends(require_session_role(*MANAGE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    """Run one cheap authenticated call against the provider, where one exists."""
    return await service.run_connection_test(db, org_id=current_user["org_id"], provider=provider)
