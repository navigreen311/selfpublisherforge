"""Outbound webhooks API, mounted by ``main.py`` at ``/api/v1/webhooks``.

Owner/admin only: an endpoint receives the organization's event stream, so
registering one is an administrative act. Every lookup is scoped to the
caller's organization (explicit filter + tenant guard); another org's ids
answer 404.

Nothing here sends HTTP. "Send test event" writes a delivery and enqueues the
``webhooks.deliver`` Celery task, then returns 202.
"""

from __future__ import annotations

import logging
from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import require_role
from app.database import get_db
from app.modules.webhooks import service
from app.modules.webhooks.catalogue import EVENT_CATALOGUE
from app.modules.webhooks.schemas import (
    AttemptResponse,
    DeliveryDetail,
    DeliveryPage,
    DeliveryResponse,
    EndpointCreate,
    EndpointResponse,
    EndpointUpdate,
    EndpointWithSecret,
    EventTypeResponse,
    RotateSecretRequest,
    TestEventResponse,
)

logger = logging.getLogger(__name__)

ADMIN_ROLES = ("owner", "admin")
_admin = require_role(*ADMIN_ROLES)

router = APIRouter()


def enqueue_delivery(delivery_id: UUID) -> None:
    """Hand one delivery to the worker. If the broker is down, the beat sweep
    (every 60 s) still finds the committed pending row."""
    from app.core.tenant import get_current_org
    from app.tasks.webhooks import deliver

    org_id = get_current_org()
    if org_id is None:  # no request org: leave it to the sweep
        logger.warning("webhook delivery %s enqueued outside an org context; the sweep will pick it up", delivery_id)
        return
    try:
        # The delivery belongs to the caller's org (the request's tenant
        # context); the task is org-scoped per delivery (P-23).
        deliver.apply_async(kwargs={"delivery_id": str(delivery_id), "org_id": str(org_id)})
    except Exception:  # broker unavailable: the sweep is the fallback
        logger.warning("could not enqueue webhook delivery %s; the sweep will pick it up", delivery_id, exc_info=True)


@router.get("/event-types", response_model=list[EventTypeResponse])
async def list_event_types(current_user: dict = Depends(_admin)):
    """The event catalogue endpoints can subscribe to (also ``prefix.*`` and ``*``)."""
    return list(EVENT_CATALOGUE)


@router.get("/endpoints", response_model=list[EndpointResponse])
async def list_endpoints(current_user: dict = Depends(_admin), db: AsyncSession = Depends(get_db)):
    return [service.endpoint_to_dict(e) for e in await service.list_endpoints(db, current_user["org_id"])]


@router.post("/endpoints", response_model=EndpointWithSecret, status_code=status.HTTP_201_CREATED)
async def create_endpoint(
    data: EndpointCreate,
    current_user: dict = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Register an endpoint. The response carries the signing secret -- the only
    time it is ever shown."""
    endpoint, secret = await service.create_endpoint(db, current_user["org_id"], current_user["user_id"], data)
    return {**service.endpoint_to_dict(endpoint), "secret": secret}


@router.get("/endpoints/{endpoint_id}", response_model=EndpointResponse)
async def get_endpoint(endpoint_id: UUID, current_user: dict = Depends(_admin), db: AsyncSession = Depends(get_db)):
    return service.endpoint_to_dict(await service.get_endpoint(db, current_user["org_id"], endpoint_id))


@router.patch("/endpoints/{endpoint_id}", response_model=EndpointResponse)
async def update_endpoint(
    endpoint_id: UUID,
    data: EndpointUpdate,
    current_user: dict = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Change URL, subscriptions, description, or toggle ``is_active``.
    Re-activating a disabled endpoint resets its failure counter."""
    endpoint = await service.update_endpoint(db, current_user["org_id"], current_user["user_id"], endpoint_id, data)
    return service.endpoint_to_dict(endpoint)


@router.delete("/endpoints/{endpoint_id}", status_code=status.HTTP_204_NO_CONTENT)
async def delete_endpoint(endpoint_id: UUID, current_user: dict = Depends(_admin), db: AsyncSession = Depends(get_db)):
    await service.delete_endpoint(db, current_user["org_id"], current_user["user_id"], endpoint_id)


@router.post("/endpoints/{endpoint_id}/rotate-secret", response_model=EndpointWithSecret)
async def rotate_secret(
    endpoint_id: UUID,
    data: RotateSecretRequest | None = None,
    current_user: dict = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Issue a new secret (shown once). The previous secret keeps signing, as a
    second ``v1`` in the signature header, for ``overlap_hours`` (default 24)."""
    overlap = (data or RotateSecretRequest()).overlap_hours
    endpoint, secret = await service.rotate_secret(
        db, current_user["org_id"], current_user["user_id"], endpoint_id, overlap
    )
    return {**service.endpoint_to_dict(endpoint), "secret": secret}


@router.post(
    "/endpoints/{endpoint_id}/test",
    response_model=TestEventResponse,
    status_code=status.HTTP_202_ACCEPTED,
)
async def send_test_event(
    endpoint_id: UUID,
    current_user: dict = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    """Queue a ``webhook.test`` event for this endpoint. Returns at once; the
    result appears in the delivery log."""
    delivery = await service.send_test_event(db, current_user["org_id"], current_user["user_id"], endpoint_id)
    # The worker must see the row: commit before enqueueing.
    await db.commit()
    enqueue_delivery(delivery.id)
    return {
        "delivery_id": delivery.id,
        "event_id": delivery.event_id,
        "status": delivery.status,
        "message": "Test event queued; check the delivery log for the result.",
    }


@router.get("/endpoints/{endpoint_id}/deliveries", response_model=DeliveryPage)
async def list_deliveries(
    endpoint_id: UUID,
    status_filter: str | None = Query(default=None, alias="status"),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0),
    current_user: dict = Depends(_admin),
    db: AsyncSession = Depends(get_db),
):
    items, total = await service.list_deliveries(
        db, current_user["org_id"], endpoint_id, status=status_filter, limit=limit, offset=offset
    )
    return {
        "items": [DeliveryResponse.model_validate(d) for d in items],
        "total": total,
        "limit": limit,
        "offset": offset,
    }


@router.get("/deliveries/{delivery_id}", response_model=DeliveryDetail)
async def get_delivery(delivery_id: UUID, current_user: dict = Depends(_admin), db: AsyncSession = Depends(get_db)):
    delivery, attempts = await service.get_delivery(db, current_user["org_id"], delivery_id)
    base = DeliveryResponse.model_validate(delivery).model_dump()
    return {
        **base,
        "payload": delivery.payload,
        "attempts": [AttemptResponse.model_validate(a) for a in attempts],
    }
