"""Proof orders API (P-11 / roadmap P-23), mounted by ``main.py`` at
``/api/v1/proof-orders``.

GET    /vendor                           Is a print vendor configured?
GET    /print-exports[?book_id=]         Completed print-ready PDF exports to order from
GET    /                                 List the org's proof orders
POST   /                                 Create a draft order (book + export + address)
GET    /{proof_order_id}                 Detail with status history
POST   /{proof_order_id}/quote           Get the vendor's price (shown before submit)
POST   /{proof_order_id}/submit          Submit, confirming the quoted total
POST   /{proof_order_id}/cancel          Cancel (only before production)
POST   /{proof_order_id}/refresh         Poll the vendor for this order now
POST   /{proof_order_id}/mark-delivered  The author confirms the copy arrived

Ordering (create, quote, submit) answers 503 when no print vendor is
configured -- there is no stub vendor. Writes need an editing role.
"""

from __future__ import annotations

import uuid

from fastapi import APIRouter, Depends, Query, Request
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.proof_orders import service
from app.modules.proof_orders.schemas import (
    PrintExportOut,
    ProofOrderCreate,
    ProofOrderDetail,
    ProofOrderSubmit,
    ProofOrderSummary,
    VendorInfo,
)
from app.modules.proof_orders.vendors import VendorNotConfiguredError, configured_vendor_name, get_vendor

router = APIRouter()

# D-3 role vocabulary; module-local on purpose (no shared constants file).
WRITE_ROLES = ("owner", "admin", "editor", "writer")


def _ip(request: Request) -> str | None:
    return request.client.host if request.client else None


def _org(user: dict) -> uuid.UUID:
    return uuid.UUID(str(user["org_id"]))


@router.get("/vendor", response_model=VendorInfo, summary="Print vendor configuration")
async def vendor_info(current_user: dict = Depends(get_current_user)) -> VendorInfo:
    try:
        vendor = get_vendor()
    except VendorNotConfiguredError as exc:
        return VendorInfo(configured=False, vendor=configured_vendor_name() or None, message=str(exc))
    return VendorInfo(configured=True, vendor=vendor.name, message=None)


@router.get("/print-exports", response_model=list[PrintExportOut], summary="Print-ready exports to order from")
async def print_exports(
    book_id: uuid.UUID | None = Query(default=None),
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> list[PrintExportOut]:
    return await service.list_print_exports(db, _org(current_user), book_id=book_id)


@router.get("", response_model=list[ProofOrderSummary], summary="List proof orders")
async def list_orders(
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> list[ProofOrderSummary]:
    return await service.list_orders(db, _org(current_user))


@router.post("", response_model=ProofOrderDetail, status_code=201, summary="Create a draft proof order")
async def create_order(
    data: ProofOrderCreate,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
) -> ProofOrderDetail:
    vendor = service.require_vendor()
    user_id = current_user.get("user_id")
    order = await service.create_order(
        db, _org(current_user), uuid.UUID(str(user_id)) if user_id else None, data, vendor
    )
    return await service.to_detail(db, order)


@router.get("/{proof_order_id}", response_model=ProofOrderDetail, summary="Proof order detail")
async def get_order(
    proof_order_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(get_current_user),
) -> ProofOrderDetail:
    order = await service.get_order(db, _org(current_user), proof_order_id)
    return await service.to_detail(db, order)


@router.post("/{proof_order_id}/quote", response_model=ProofOrderDetail, summary="Quote a draft order")
async def quote_order(
    proof_order_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
) -> ProofOrderDetail:
    order = await service.get_order(db, _org(current_user), proof_order_id)
    vendor = service.require_vendor()
    await service.quote_order(db, order, vendor)
    return await service.to_detail(db, order)


@router.post("/{proof_order_id}/submit", response_model=ProofOrderDetail, summary="Submit to the print vendor")
async def submit_order(
    proof_order_id: uuid.UUID,
    data: ProofOrderSubmit,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
) -> ProofOrderDetail:
    order = await service.get_order(db, _org(current_user), proof_order_id)
    vendor = service.require_vendor()
    await service.submit_order(db, order, vendor, data, actor_user_id=current_user.get("user_id"), ip=_ip(request))
    return await service.to_detail(db, order)


@router.post("/{proof_order_id}/cancel", response_model=ProofOrderDetail, summary="Cancel before production")
async def cancel_order(
    proof_order_id: uuid.UUID,
    request: Request,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
) -> ProofOrderDetail:
    order = await service.get_order(db, _org(current_user), proof_order_id)
    await service.cancel_order(db, order, actor_user_id=current_user.get("user_id"), ip=_ip(request))
    return await service.to_detail(db, order)


@router.post("/{proof_order_id}/refresh", response_model=ProofOrderDetail, summary="Poll the vendor now")
async def refresh_order(
    proof_order_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
) -> ProofOrderDetail:
    order = await service.get_order(db, _org(current_user), proof_order_id)
    await service.refresh_order(db, order)
    return await service.to_detail(db, order)


@router.post("/{proof_order_id}/mark-delivered", response_model=ProofOrderDetail, summary="Confirm the copy arrived")
async def mark_delivered(
    proof_order_id: uuid.UUID,
    db: AsyncSession = Depends(get_db),
    current_user: dict = Depends(require_role(*WRITE_ROLES)),
) -> ProofOrderDetail:
    order = await service.get_order(db, _org(current_user), proof_order_id)
    await service.mark_delivered(db, order)
    return await service.to_detail(db, order)
