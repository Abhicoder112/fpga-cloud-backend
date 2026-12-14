"""User-facing device endpoints. Device-authenticated endpoints (heartbeat, identify,
commands) are added in Parts 5 and 6."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import CurrentUser, DbDep
from app.api.pagination import PaginationDep
from app.api.path_params import DeviceIdDep, ProjectIdDep
from app.api.responses import USER_AUTH_RESPONSES
from app.repositories.devices import SqlDeviceRepository
from app.schemas.common import ErrorResponse
from app.core.device_status import compute_status, seconds_since
from app.constants import ONLINE_THRESHOLD_SECONDS
from app.schemas.device import (
    CredentialOut,
    DeviceCreate,
    DeviceCreateResponse,
    DeviceOut,
    DevicePage,
    DeviceStatusOut,
    reported_fpga_from_row,
    to_device_out,
)
from app.services.devices import DeviceService

router = APIRouter(prefix="/devices", tags=["devices"])
project_router = APIRouter(prefix="/projects/{project_id}/devices", tags=["devices"])

_PROJECT_NOT_FOUND = {404: {"model": ErrorResponse, "description": "Project not found (missing, deleted or not yours)"}}
_DEVICE_NOT_FOUND = {404: {"model": ErrorResponse, "description": "Device not found (missing, deleted project or not yours)"}}


def get_device_service(db: DbDep) -> DeviceService:
    return DeviceService(db, SqlDeviceRepository())


DeviceServiceDep = Annotated[DeviceService, Depends(get_device_service)]


@project_router.post(
    "",
    response_model=DeviceCreateResponse,
    status_code=201,
    summary="Register a device in a project",
    description=(
        "Returns the device and its **one-time credential**. The credential is not stored (only its "
        "SHA-256 hash is) and cannot be shown again; flash it onto the ESP32 and send it as "
        "`Authorization: Device <value>`."
    ),
    responses={**USER_AUTH_RESPONSES, **_PROJECT_NOT_FOUND, 422: {"model": ErrorResponse}},
)
async def register_device(
    user: CurrentUser, project_id: ProjectIdDep, body: DeviceCreate, service: DeviceServiceDep
) -> DeviceCreateResponse:
    registered = await service.register(
        owner_id=user.id,
        project_public_id=project_id,
        name=body.name,
        description=body.description,
        esp32_model=body.esp32_model,
        fpga_board=body.fpga_board,
        fpga_family=body.fpga_family,
        fpga_part=body.fpga_part,
    )
    return DeviceCreateResponse(
        device=to_device_out(registered.device),
        credential=CredentialOut(value=registered.credential, issued_at=registered.credential_issued_at),
    )


@project_router.get(
    "",
    response_model=DevicePage,
    summary="List the devices of one project",
    responses={**USER_AUTH_RESPONSES, **_PROJECT_NOT_FOUND},
)
async def list_project_devices(
    user: CurrentUser, project_id: ProjectIdDep, page: PaginationDep, service: DeviceServiceDep
) -> DevicePage:
    rows, total = await service.list_for_project(
        owner_id=user.id, project_public_id=project_id, limit=page.limit, offset=page.offset
    )
    return DevicePage(items=[to_device_out(r) for r in rows], total=total, limit=page.limit, offset=page.offset)


@router.get("", response_model=DevicePage, summary="List all your devices", responses=USER_AUTH_RESPONSES)
async def list_devices(user: CurrentUser, page: PaginationDep, service: DeviceServiceDep) -> DevicePage:
    rows, total = await service.list_all(owner_id=user.id, limit=page.limit, offset=page.offset)
    return DevicePage(items=[to_device_out(r) for r in rows], total=total, limit=page.limit, offset=page.offset)


@router.get(
    "/{device_id}",
    response_model=DeviceOut,
    summary="Get a device",
    responses={**USER_AUTH_RESPONSES, **_DEVICE_NOT_FOUND},
)
async def get_device(user: CurrentUser, device_id: DeviceIdDep, service: DeviceServiceDep) -> DeviceOut:
    return to_device_out(await service.get(owner_id=user.id, device_public_id=device_id))


@router.get(
    "/{device_id}/status",
    response_model=DeviceStatusOut,
    summary="Live status of a device",
    description="`online` if the last heartbeat was within 90 seconds, `offline` if older, `unknown` if never seen.",
    responses={**USER_AUTH_RESPONSES, **_DEVICE_NOT_FOUND},
)
async def get_device_status(user: CurrentUser, device_id: DeviceIdDep, service: DeviceServiceDep) -> DeviceStatusOut:
    row, pending = await service.get_status(owner_id=user.id, device_public_id=device_id)
    return DeviceStatusOut(
        device_id=row.public_id,
        status=compute_status(row.last_seen_at, row.db_now),  # type: ignore[arg-type]
        last_seen=row.last_seen_at,
        seconds_since_last_seen=seconds_since(row.last_seen_at, row.db_now),
        online_threshold_seconds=ONLINE_THRESHOLD_SECONDS,
        firmware_version=row.firmware_version,
        wifi_connected=row.wifi_connected,
        fpga_connected=row.fpga_connected,
        running_fpga_version=row.running_fpga_version,
        identity_status=row.identity_status,  # type: ignore[arg-type]
        reported_fpga=reported_fpga_from_row(row),
        pending_commands=pending,
    )
