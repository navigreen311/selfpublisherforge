"""Settings API router: an aggregator of the settings sub-modules.

Split by P-00 (platform sprint) so that four packages can work on settings
without editing one shared file. Each sub-module owns its routes and service:

    integrations/   GET  /integrations/status                       (P-22)
    organization/   GET|PATCH /organization                         (P-04)
    security/       /security/* -- password, 2FA, sessions, history (P-01)
    api_keys/       /api-keys*                                      (P-01)
    webhooks/       /webhooks*                                      (P-06)
    notifications/  GET|PATCH /notifications                        (P-08)

Nobody edits this file during the sprint: add routes to your sub-module's
router. The inclusion order below is the original route order, so path
matching and the OpenAPI document are unchanged by the split.
"""

from fastapi import APIRouter

from app.modules.settings.api_keys.router import router as api_keys_router
from app.modules.settings.integrations.router import router as integrations_router
from app.modules.settings.notifications.router import router as notifications_router
from app.modules.settings.organization.router import router as organization_router
from app.modules.settings.security.router import router as security_router
from app.modules.settings.webhooks.router import router as webhooks_router

router = APIRouter()

for _sub_router in (
    integrations_router,
    organization_router,
    security_router,
    api_keys_router,
    webhooks_router,
    notifications_router,
):
    router.include_router(_sub_router)
