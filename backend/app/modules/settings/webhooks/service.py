"""Settings service: webhooks.

Thin adapter over ``app.modules.webhooks.service`` that keeps the shape the
settings API has always returned (``id, url, events, status,
last_delivery_at, last_response_code, created_at``). It used to return
hard-coded data and fake success; every call now reads or writes real
``webhook_endpoints`` rows for the caller's organization.

``status`` maps to the endpoint: ``active`` / ``inactive`` (toggled off) /
``disabled`` (turned off automatically after repeated failures). Sending
``status: "active"`` re-enables an endpoint, ``"inactive"`` turns it off.
"""

from __future__ import annotations

from typing import Any
from uuid import UUID

from sqlalchemy.ext.asyncio import AsyncSession

from app.core.exceptions import ValidationError as AppValidationError
from app.modules.webhooks import service as webhooks
from app.modules.webhooks.models import WebhookEndpoint
from app.modules.webhooks.schemas import EndpointCreate, EndpointUpdate

_STATUS_TO_ACTIVE = {"active": True, "inactive": False, "disabled": False}


def _to_settings_shape(endpoint: WebhookEndpoint) -> dict[str, Any]:
    return {
        "id": endpoint.id,
        "url": endpoint.url,
        "events": list(endpoint.event_types or []),
        "status": webhooks.endpoint_status(endpoint),
        "last_delivery_at": endpoint.last_delivery_at,
        "last_response_code": endpoint.last_response_code,
        "created_at": endpoint.created_at,
    }


def _validated(model: type[EndpointCreate] | type[EndpointUpdate], payload: dict[str, Any]) -> Any:
    from pydantic import ValidationError

    try:
        return model.model_validate(payload)
    except ValidationError as exc:
        raise AppValidationError("Invalid webhook", details=exc.errors(include_url=False)) from exc


async def list_webhooks(db: AsyncSession, org_id: UUID) -> list[dict]:
    """List the organization's webhook endpoints."""
    return [_to_settings_shape(e) for e in await webhooks.list_endpoints(db, org_id)]


async def create_webhook(db: AsyncSession, org_id: UUID, data: dict, actor_user_id: UUID | None = None) -> dict:
    """Register an endpoint. The returned dict includes ``secret`` (shown once)."""
    payload = _validated(EndpointCreate, {"url": data.get("url", ""), "event_types": data.get("events") or []})
    endpoint, secret = await webhooks.create_endpoint(db, org_id, actor_user_id, payload)
    return {**_to_settings_shape(endpoint), "secret": secret}


async def update_webhook(
    db: AsyncSession, org_id: UUID, webhook_id: UUID, data: dict, actor_user_id: UUID | None = None
) -> dict:
    """Update URL, events or status of an endpoint."""
    fields: dict[str, Any] = {}
    if data.get("url") is not None:
        fields["url"] = data["url"]
    if data.get("events") is not None:
        fields["event_types"] = data["events"]
    if data.get("status") is not None:
        if data["status"] not in _STATUS_TO_ACTIVE:
            raise AppValidationError("status must be 'active' or 'inactive'")
        fields["is_active"] = _STATUS_TO_ACTIVE[data["status"]]
    endpoint = await webhooks.update_endpoint(db, org_id, actor_user_id, webhook_id, _validated(EndpointUpdate, fields))
    return _to_settings_shape(endpoint)


async def delete_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID, actor_user_id: UUID | None = None) -> dict:
    """Delete an endpoint and its delivery log."""
    await webhooks.delete_endpoint(db, org_id, actor_user_id, webhook_id)
    return {"message": "Webhook deleted successfully"}


async def test_webhook(db: AsyncSession, org_id: UUID, webhook_id: UUID, actor_user_id: UUID | None = None) -> dict:
    """Queue a ``webhook.test`` delivery. Nothing is sent inline: the caller
    commits and enqueues; the result appears in the delivery log."""
    delivery = await webhooks.send_test_event(db, org_id, actor_user_id, webhook_id)
    # No "success"/"status_code" here: the old mock reported a delivery that
    # never happened. The outcome is only known once the worker has tried.
    return {
        "queued": True,
        "delivery_id": delivery.id,
        "event_id": delivery.event_id,
        "status": delivery.status,
    }
