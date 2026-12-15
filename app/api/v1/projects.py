from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends, Response

from app.api.deps import AccessTokenDep, CurrentUser, SupabaseDep
from app.api.pagination import PaginationDep
from app.api.path_params import ProjectIdDep
from app.api.responses import USER_AUTH_RESPONSES
from app.repositories.projects import SupabaseProjectRepository
from app.repositories.rows import ProjectRow
from app.schemas.common import ErrorResponse
from app.schemas.project import ProjectCreate, ProjectOut, ProjectPage, ProjectUpdate
from app.services.projects import ProjectService

router = APIRouter(prefix="/projects", tags=["projects"])

_NOT_FOUND = {404: {"model": ErrorResponse, "description": "Project not found (missing, deleted or not yours)"}}


def get_project_service(gateway: SupabaseDep) -> ProjectService:
    return ProjectService(SupabaseProjectRepository(gateway))


ProjectServiceDep = Annotated[ProjectService, Depends(get_project_service)]


def to_project_out(row: ProjectRow) -> ProjectOut:
    return ProjectOut(
        id=row.id,
        project_id=row.public_id,
        name=row.name,
        description=row.description,
        device_count=row.device_count,
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


@router.post(
    "",
    response_model=ProjectOut,
    status_code=201,
    summary="Create a project",
    responses={**USER_AUTH_RESPONSES, 422: {"model": ErrorResponse}},
)
async def create_project(user: CurrentUser, token: AccessTokenDep, body: ProjectCreate, service: ProjectServiceDep) -> ProjectOut:
    row = await service.create(token=token, name=body.name, description=body.description)
    return to_project_out(row)


@router.get("", response_model=ProjectPage, summary="List your projects", responses=USER_AUTH_RESPONSES)
async def list_projects(user: CurrentUser, token: AccessTokenDep, page: PaginationDep, service: ProjectServiceDep) -> ProjectPage:
    rows, total = await service.list(token=token, owner_id=user.id, limit=page.limit, offset=page.offset)
    return ProjectPage(items=[to_project_out(r) for r in rows], total=total, limit=page.limit, offset=page.offset)


@router.get(
    "/{project_id}",
    response_model=ProjectOut,
    summary="Get a project",
    responses={**USER_AUTH_RESPONSES, **_NOT_FOUND},
)
async def get_project(user: CurrentUser, token: AccessTokenDep, project_id: ProjectIdDep, service: ProjectServiceDep) -> ProjectOut:
    return to_project_out(await service.get(token=token, owner_id=user.id, public_id=project_id))


@router.patch(
    "/{project_id}",
    response_model=ProjectOut,
    summary="Update a project's name or description",
    responses={**USER_AUTH_RESPONSES, **_NOT_FOUND, 422: {"model": ErrorResponse}},
)
async def update_project(
    user: CurrentUser, token: AccessTokenDep, project_id: ProjectIdDep, body: ProjectUpdate, service: ProjectServiceDep
) -> ProjectOut:
    row = await service.update(token=token, owner_id=user.id, public_id=project_id, changes=body.changes())
    return to_project_out(row)


@router.delete(
    "/{project_id}",
    status_code=204,
    response_class=Response,
    summary="Delete a project",
    description="Deletes the project. Rejected by the database while rules such as active update jobs apply.",
    responses={**USER_AUTH_RESPONSES, **_NOT_FOUND},
)
async def delete_project(user: CurrentUser, token: AccessTokenDep, project_id: ProjectIdDep, service: ProjectServiceDep) -> Response:
    await service.delete(token=token, owner_id=user.id, public_id=project_id)
    return Response(status_code=204)
