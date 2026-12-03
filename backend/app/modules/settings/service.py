"""Settings service layer -- compatibility re-exports.

The implementations moved into the settings sub-modules (P-00 split):
``organization``, ``security``, ``api_keys``, ``webhooks``, ``notifications``
and ``integrations``. Import from the sub-module you own; this module only
keeps existing ``from app.modules.settings.service import ...`` imports working.
"""

from app.modules.settings.api_keys.service import (
    create_api_key,
    delete_api_key,
    list_api_keys,
    regenerate_api_key,
)
from app.modules.settings.integrations.service import get_integrations_status
from app.modules.settings.notifications.service import (
    get_notification_prefs,
    update_notification_prefs,
)
from app.modules.settings.organization.service import (
    get_org_settings,
    update_org_settings,
)
from app.modules.settings.security.service import (
    _describe_user_agent,
    change_password,
    disable_2fa,
    enable_2fa,
    get_login_history,
    get_sessions,
    revoke_all_sessions,
    revoke_session,
)
from app.modules.settings.webhooks.service import (
    create_webhook,
    delete_webhook,
    list_webhooks,
    test_webhook,
    update_webhook,
)

__all__ = [
    "_describe_user_agent",
    "change_password",
    "create_api_key",
    "create_webhook",
    "delete_api_key",
    "delete_webhook",
    "disable_2fa",
    "enable_2fa",
    "get_integrations_status",
    "get_login_history",
    "get_notification_prefs",
    "get_org_settings",
    "get_sessions",
    "list_api_keys",
    "list_webhooks",
    "regenerate_api_key",
    "revoke_all_sessions",
    "revoke_session",
    "test_webhook",
    "update_notification_prefs",
    "update_org_settings",
    "update_webhook",
]
