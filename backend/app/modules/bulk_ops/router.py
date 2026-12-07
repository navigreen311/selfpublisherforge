"""Bulk project operations (P-09, roadmap P-26) -- mounted by ``main.py`` at ``/api/v1/bulk``.

Do not add an ``include_router`` call anywhere else -- the registration block
in ``main.py`` is frozen and guarded by
``tests/unit/test_main_router_registration_is_frozen.py``.

Mutations need a writing role for the request at all (a viewer gets 403), and
then every item is authorised on its own (see ``service.py``). Results are
per item: the response is 200 with ``failed > 0`` when some items were
refused. Export is a read, open to every role, and returns the file itself.
"""

from fastapi import APIRouter, Depends, Response
from sqlalchemy.ext.asyncio import AsyncSession

from app.core.dependencies import get_current_user, require_role
from app.database import get_db
from app.modules.bulk_ops import schemas, service

router = APIRouter()


@router.post("/projects/status", response_model=schemas.BulkResult, summary="Bulk change project status")
async def bulk_status(
    body: schemas.BulkStatusRequest,
    current_user=Depends(require_role(*service.WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.bulk_set_status(db, current_user, body.project_ids, body.status)


@router.post("/projects/tags", response_model=schemas.BulkResult, summary="Bulk add/remove project tags")
async def bulk_tags(
    body: schemas.BulkTagRequest,
    current_user=Depends(require_role(*service.WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.bulk_tag(db, current_user, body.project_ids, body.add, body.remove)


@router.post(
    "/projects/delete",
    response_model=schemas.BulkResult,
    summary="Bulk soft-delete projects",
    description="Soft delete. Every deleted project is recorded in the audit log (project.deleted).",
)
async def bulk_delete(
    body: schemas.BulkDeleteRequest,
    current_user=Depends(require_role(*service.WRITE_ROLES)),
    db: AsyncSession = Depends(get_db),
):
    return await service.bulk_delete(db, current_user, body.project_ids)


@router.post(
    "/projects/export",
    summary="Export selected projects",
    description=(
        "Returns a CSV or JSON file of the selected projects as an attachment. Ids the caller "
        "cannot read are left out: the count is in X-Bulk-Failed and the ids in "
        "X-Bulk-Failed-Ids (JSON also lists them under `failed`)."
    ),
    responses={200: {"content": {"text/csv": {}, "application/json": {}}}},
)
async def bulk_export(
    body: schemas.BulkExportRequest,
    current_user=Depends(get_current_user),
    db: AsyncSession = Depends(get_db),
):
    export = await service.bulk_export(db, current_user, body.project_ids, body.format)
    return Response(
        content=export.content,
        media_type=export.media_type,
        headers={
            "Content-Disposition": f'attachment; filename="{export.filename}"',
            "X-Bulk-Exported": str(len(export.exported)),
            "X-Bulk-Failed": str(len(export.failed)),
            "X-Bulk-Failed-Ids": ",".join(str(f.project_id) for f in export.failed),
            "Cache-Control": "no-store",
        },
    )
