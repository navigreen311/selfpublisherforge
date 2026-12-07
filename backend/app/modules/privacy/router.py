"""Privacy routes (P-12): personal data export and account erasure.

Mounted by ``main.py`` at ``/api/v1/privacy`` (tag ``privacy``). Every route
acts on the authenticated user only: no route accepts a user id, and a
request id that is not the caller's own answers 404.

    GET  /requests                      the caller's export/erasure requests
    GET  /inventory                     what is exported and what erasure does
    POST /exports                       request an export (built by privacy.export)
    GET  /exports/{request_id}/download the bundle (owner only, until it expires)
    POST /erasure                       schedule erasure (password re-auth, grace period)
    POST /erasure/{request_id}/cancel   cancel a scheduled erasure
"""

from __future__ import annotations

import logging
import uuid
from datetime import datetime

from fastapi import APIRouter, Depends, Request, Response, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.config import get_settings
from app.core.dependencies import get_current_user
from app.core.exceptions import AppException
from app.database import get_db
from app.modules.privacy import service
from app.modules.privacy.registry import describe_inventory
from app.modules.privacy.schemas import ErasureRequestIn, InventoryOut, PrivacyRequestList, PrivacyRequestOut

logger = logging.getLogger(__name__)

router = APIRouter()


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _ids(current_user: dict) -> tuple[uuid.UUID, uuid.UUID]:
    return uuid.UUID(str(current_user["user_id"])), uuid.UUID(str(current_user["org_id"]))


# Celery hand-off. Kept as module functions so tests can replace them; the
# task module is imported lazily so the API process does not need a broker
# connection to import this router.
# The org is the caller's (the request was created for the current user), read
# from the request's tenant context: the tasks are org-scoped (P-23).
def _request_org() -> str:
    from app.core.tenant import get_current_org

    org = get_current_org()
    if org is None:
        raise RuntimeError("privacy task enqueued outside an org-scoped request")
    return str(org)


def enqueue_export(request_id: uuid.UUID) -> None:
    from app.tasks.privacy import export_user_data

    export_user_data.delay(str(request_id), org_id=_request_org())


def enqueue_erasure(request_id: uuid.UUID, eta: datetime | None) -> None:
    from app.tasks.privacy import erase_user

    erase_user.apply_async(args=[str(request_id)], kwargs={"org_id": _request_org()}, eta=eta)


@router.get("/requests", response_model=PrivacyRequestList)
async def list_my_requests(
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PrivacyRequestList:
    user_id, org_id = _ids(current_user)
    reqs = await service.list_requests(db, user_id=user_id, org_id=org_id)
    return PrivacyRequestList(
        items=[PrivacyRequestOut.model_validate(r) for r in reqs],
        export_ttl_hours=get_settings().PRIVACY_EXPORT_TTL_HOURS,
        erasure_grace_days=service.ERASURE_GRACE_PERIOD.days,
    )


@router.get("/inventory", response_model=InventoryOut)
async def data_inventory(current_user: dict = Depends(get_current_user)) -> InventoryOut:
    return InventoryOut(sections=describe_inventory())


@router.post("/exports", response_model=PrivacyRequestOut, status_code=status.HTTP_202_ACCEPTED)
async def request_export(
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PrivacyRequestOut:
    user_id, org_id = _ids(current_user)
    req = await service.create_export_request(db, user_id=user_id, org_id=org_id, ip=_ip(request))
    # Commit before queueing, or the worker can look for a row that is not there yet.
    await db.commit()
    try:
        enqueue_export(req.id)
    except Exception as exc:
        logger.error("privacy: could not queue export %s", req.id, exc_info=True)
        await service.mark_export_failed(db, req, "The export could not be queued. Try again later.")
        await db.commit()
        raise AppException(503, "QUEUE_UNAVAILABLE", "The export could not be queued. Try again later.") from exc
    await db.refresh(req)
    return PrivacyRequestOut.model_validate(req)


@router.get("/exports/{request_id}/download")
async def download_export(
    request_id: uuid.UUID,
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> Response:
    user_id, org_id = _ids(current_user)
    try:
        data, filename = await service.fetch_export(
            db, user_id=user_id, org_id=org_id, request_id=request_id, ip=_ip(request)
        )
    except AppException as exc:
        if exc.status_code == 410:
            await db.commit()  # keep the expired status we just recorded
        raise
    return Response(
        content=data,
        media_type="application/zip",
        headers={
            "Content-Disposition": f'attachment; filename="{filename}"',
            "Cache-Control": "no-store",
        },
    )


@router.post("/erasure", response_model=PrivacyRequestOut, status_code=status.HTTP_201_CREATED)
async def request_erasure(
    body: ErasureRequestIn,
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PrivacyRequestOut:
    if not body.confirm:
        raise AppException(422, "CONFIRMATION_REQUIRED", "Confirm that you want your account erased.")
    user_id, org_id = _ids(current_user)
    req = await service.request_erasure(db, user_id=user_id, org_id=org_id, password=body.password, ip=_ip(request))
    await db.commit()
    try:
        enqueue_erasure(req.id, req.scheduled_for)
    except Exception:
        # The request stays scheduled; the privacy.erase sweep (no arguments)
        # picks up every due request, so a broker outage delays, never loses, it.
        logger.error("privacy: could not queue erasure %s", req.id, exc_info=True)
    await db.refresh(req)
    return PrivacyRequestOut.model_validate(req)


@router.post("/erasure/{request_id}/cancel", response_model=PrivacyRequestOut)
async def cancel_erasure(
    request_id: uuid.UUID,
    request: Request,
    current_user: dict = Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
) -> PrivacyRequestOut:
    user_id, org_id = _ids(current_user)
    req = await service.cancel_erasure(db, user_id=user_id, org_id=org_id, request_id=request_id, ip=_ip(request))
    await db.commit()
    await db.refresh(req)
    return PrivacyRequestOut.model_validate(req)
