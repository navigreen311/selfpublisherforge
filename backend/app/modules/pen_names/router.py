"""Pen names (P-09, roadmap P-20) -- mounted by ``main.py`` at ``/api/v1/pen-names``.

Do not add an ``include_router`` call anywhere else -- the registration block
in ``main.py`` is frozen and guarded by
``tests/unit/test_main_router_registration_is_frozen.py``.

Reads are open to every role in the org; writes need a writing role (D-3).
Assigning a pen name to a project is ``PUT /api/v1/projects/{id}/pen-name``.
"""

from uuid import UUID

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.pen_names import schemas, service

router = APIRouter()

WRITE_ROLES = ("owner", "admin", "editor", "writer")


@router.get("/", response_model=schemas.PenNameListResponse, summary="List pen names")
async def list_pen_names(current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await service.list_pen_names(db, current_user["org_id"])


@router.post(
    "/",
    response_model=schemas.PenNameResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Create pen name",
)
async def create_pen_name(
    body: schemas.PenNameCreate,
    current_user=Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.create_pen_name(db, current_user["org_id"], body)


@router.get("/default", response_model=schemas.DefaultPenNameResponse, summary="Get the default pen name")
async def get_default(current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return schemas.DefaultPenNameResponse(
        default_pen_name_id=await service.default_pen_name_id(db, current_user["org_id"])
    )


@router.put(
    "/default",
    response_model=schemas.DefaultPenNameResponse,
    summary="Set the default pen name",
    description="New projects created without a pen name get the default. `null` clears it.",
)
async def set_default(
    body: schemas.DefaultPenNameRequest,
    current_user=Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return schemas.DefaultPenNameResponse(
        default_pen_name_id=await service.set_default(db, current_user["org_id"], body.pen_name_id)
    )


@router.get(
    "/analytics",
    response_model=schemas.PenNameAnalyticsList,
    summary="Per-pen-name analytics",
    description="Project and book counts, and royalty revenue attributable through books. "
    "`revenue_basis` states exactly what is summed.",
)
async def analytics(current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await service.analytics(db, current_user["org_id"])


@router.get("/{pen_name_id}", response_model=schemas.PenNameResponse, summary="Get pen name")
async def get_pen_name(pen_name_id: UUID, current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)):
    return await service.get_pen_name(db, current_user["org_id"], pen_name_id)


@router.get(
    "/{pen_name_id}/analytics",
    response_model=schemas.PenNameAnalytics,
    summary="Analytics for one pen name",
)
async def pen_name_analytics(
    pen_name_id: UUID, current_user=Depends(get_current_user), db: AsyncSession = Depends(get_db)
):
    result = await service.analytics(db, current_user["org_id"], pen_name_id)
    return result.items[0]


@router.patch("/{pen_name_id}", response_model=schemas.PenNameResponse, summary="Update pen name")
async def update_pen_name(
    pen_name_id: UUID,
    body: schemas.PenNameUpdate,
    current_user=Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.update_pen_name(db, current_user["org_id"], pen_name_id, body)


@router.delete(
    "/{pen_name_id}",
    response_model=schemas.PenNameDeleteResponse,
    summary="Delete pen name",
    description=(
        "Soft delete. If live projects use this pen name the request is refused with "
        "409 PEN_NAME_IN_USE (error.details lists the projects) unless `reassign_to` "
        "names another pen name to move them to, or `unassign=true` clears them."
    ),
)
async def delete_pen_name(
    pen_name_id: UUID,
    reassign_to: UUID | None = Query(None, description="Move the pen name's projects to this pen name"),
    unassign: bool = Query(False, description="Leave the pen name's projects with no pen name"),
    current_user=Depends(require_role(*WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.delete_pen_name(
        db,
        current_user["org_id"],
        pen_name_id,
        actor_user_id=current_user.get("user_id"),
        reassign_to=reassign_to,
        unassign=unassign,
    )
