"""ESP32-facing endpoints. Authenticated with a device credential, never with a user token."""

from __future__ import annotations

from typing import Annotated

from fastapi import APIRouter, Depends

from app.api.deps import DbDep, SettingsDep
from app.api.device_auth import DeviceAuthIdDep, DeviceCredentialDep
from app.api.path_params import CommandIdDep
from app.api.responses import DEVICE_AUTH_RESPONSES
from app.repositories.commands import SqlCommandRepository
from app.repositories.device_comm import SqlDeviceCommRepository
from app.schemas.commands import AckRequest, AckResponse, CommandOut, NextCommandResponse
from app.schemas.device_comm import HeartbeatRequest, HeartbeatResponse, IdentifyRequest, IdentifyResponse
from app.schemas.common import ErrorResponse
from app.services.commands import CommandService
from app.services.device_comm import DeviceCommService, HeartbeatData, IdentifyData

router = APIRouter(prefix="/devices", tags=["device communication"])


def get_device_comm_service(db: DbDep) -> DeviceCommService:
    return DeviceCommService(db, SqlDeviceCommRepository())


DeviceCommServiceDep = Annotated[DeviceCommService, Depends(get_device_comm_service)]


@router.post(
    "/heartbeat",
    response_model=HeartbeatResponse,
    summary="Device heartbeat (every 30 s)",
    description=(
        "Authenticated with `Authorization: Device <credential>`; `device_id` in the body must belong to "
        "that credential. The server records `last_seen` with its own clock. Repeating a heartbeat is harmless."
    ),
    responses=DEVICE_AUTH_RESPONSES,
)
async def heartbeat(
    credential: DeviceCredentialDep, body: HeartbeatRequest, service: DeviceCommServiceDep
) -> HeartbeatResponse:
    result = await service.heartbeat(
        credential_hash=credential.hash,
        data=HeartbeatData(
            device_id=body.device_id,
            firmware_version=body.firmware_version,
            wifi_connected=body.wifi_connected,
            fpga_connected=body.fpga_connected,
            running_fpga_version=body.running_fpga_version,
            fpga_board=body.fpga_board,
            fpga_family=body.fpga_family,
            fpga_part=body.fpga_part,
        ),
    )
    return HeartbeatResponse(device_status=result.status, last_seen=result.last_seen)  # type: ignore[arg-type]


@router.post(
    "/{device_id}/identify",
    response_model=IdentifyResponse,
    summary="Report the identity of the connected FPGA",
    description=(
        "The ESP32 reports what the FPGA answered over UART. The result is compared with the hardware "
        "declared at registration (`matched`, `partial` or `mismatch`); a mismatch is recorded, never "
        "silently accepted. Does not change `last_seen`."
    ),
    responses=DEVICE_AUTH_RESPONSES,
)
async def identify(
    credential: DeviceCredentialDep,
    device_id: DeviceAuthIdDep,
    body: IdentifyRequest,
    service: DeviceCommServiceDep,
) -> IdentifyResponse:
    result = await service.identify(
        credential_hash=credential.hash,
        device_public_id=device_id,
        data=IdentifyData(
            family=body.fpga_family,
            part=body.fpga_part,
            protocol_version=body.protocol_version,
            board=body.fpga_board,
            board_id=body.board_id,
            fpga_id=body.fpga_id,
            hw_revision=body.hw_revision,
            design_version=body.design_version,
        ),
    )
    return IdentifyResponse(
        device_id=result.device_id,
        identity_status=result.identity_status,  # type: ignore[arg-type]
        recorded_at=result.recorded_at,
    )


def get_command_service(db: DbDep, settings: SettingsDep) -> CommandService:
    return CommandService(
        db,
        SqlDeviceCommRepository(),
        SqlCommandRepository(),
        lease_seconds=settings.command_lease_seconds,
        max_attempts=settings.command_max_attempts,
        retry_backoff_seconds=settings.command_retry_backoff_seconds,
    )


CommandServiceDep = Annotated[CommandService, Depends(get_command_service)]


@router.get(
    "/{device_id}/commands/next",
    response_model=NextCommandResponse,
    summary="Poll for the next command (leases it)",
    description=(
        "Leases the oldest available command and returns it with its `attempt` number; always 200, "
        "with `{\"command\": null}` when there is nothing to do. **This GET has a side effect by design**: "
        "the command stays leased until it is acknowledged or the lease expires, after which it is "
        "offered again (at-least-once delivery, so handlers must be idempotent)."
    ),
    responses=DEVICE_AUTH_RESPONSES,
)
async def next_command(
    credential: DeviceCredentialDep, device_id: DeviceAuthIdDep, service: CommandServiceDep
) -> NextCommandResponse:
    command = await service.next_command(credential_hash=credential.hash, device_public_id=device_id)
    if command is None:
        return NextCommandResponse(command=None)
    assert command.lease_expires_at is not None
    return NextCommandResponse(
        command=CommandOut(
            id=command.id,
            type=command.command_type,
            payload=command.payload,
            attempt=command.attempts,
            max_attempts=command.max_attempts,
            lease_expires_at=command.lease_expires_at,
            created_at=command.created_at,
        )
    )


@router.post(
    "/{device_id}/commands/{command_id}/ack",
    response_model=AckResponse,
    summary="Acknowledge a leased command",
    description=(
        "Report the outcome of the attempt received from `commands/next`. Repeating the same "
        "acknowledgment returns 200 again; a different outcome for a finished command, or a stale "
        "`attempt`, returns 409. `retryable=true` with `outcome=failed` re-queues the command after "
        "a backoff while attempts remain."
    ),
    responses={
        **DEVICE_AUTH_RESPONSES,
        404: {"model": ErrorResponse, "description": "No such command for this device"},
        409: {"model": ErrorResponse, "description": "Acknowledgment conflicts with the command's state"},
    },
)
async def acknowledge_command(
    credential: DeviceCredentialDep,
    device_id: DeviceAuthIdDep,
    command_id: CommandIdDep,
    body: AckRequest,
    service: CommandServiceDep,
) -> AckResponse:
    result = await service.acknowledge(
        credential_hash=credential.hash,
        device_public_id=device_id,
        command_id=command_id,
        attempt=body.attempt,
        outcome=body.outcome,
        result=body.result,
        error_message=body.error_message,
        retryable=body.retryable,
    )
    return AckResponse(command_id=result.command_id, status=result.status, attempts=result.attempts)  # type: ignore[arg-type]
