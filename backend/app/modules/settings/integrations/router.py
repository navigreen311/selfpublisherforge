"""Settings API: integrations routes (mounted under /api/v1/settings by the aggregator).

Moved from app/modules/settings/router.py by the P-00 settings split.
"""

from fastapi import APIRouter, Depends

from app.core.dependencies import require_role
from app.modules.settings.integrations import service

router = APIRouter()

# D-3 role vocabulary; module-local on purpose (no shared constants file).
WRITE_ROLES = ("owner", "admin", "editor", "writer")


@router.get("/integrations/status")
async def get_integrations_status(
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
):
    """Get configured/not-configured status for each integration."""
    return service.get_integrations_status()
