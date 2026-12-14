"""Heartbeat and identification. Pure Python: database and repository are injected.

Every operation authenticates and writes inside ONE transaction. All authentication
failures raise the same InvalidDeviceCredentialError, whatever the cause (malformed or
unknown credential, credential belonging to a different device, device in a deleted
project), so callers learn nothing about which IDs exist."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from app.core.device_status import compute_status
from app.core.identity import evaluate_identity
from app.core.security import hashes_equal, public_ids_equal
from app.errors import InvalidDeviceCredentialError
from app.repositories.rows import DeviceIdentity, HeartbeatIdentity

if TYPE_CHECKING:
    from app.db.session import Database


class DeviceCommRepository(Protocol):
    async def authenticate(self, conn: Any, *, credential_hash: str) -> DeviceIdentity | None: ...

    async def record_heartbeat(
        self,
        conn: Any,
        *,
        device_id: str,
        firmware_version: str,
        wifi_connected: bool,
        fpga_connected: bool,
        running_fpga_version: str | None,
        identity: HeartbeatIdentity | None,
    ) -> tuple[datetime, datetime]: ...

    async def record_identity(
        self,
        conn: Any,
        *,
        device_id: str,
        board: str | None,
        family: str,
        part: str,
        fpga_id: str | None,
        board_id: str | None,
        hw_revision: str | None,
        design_version: str | None,
        protocol_version: str,
        identity_status: str,
    ) -> datetime: ...


@dataclass(frozen=True)
class HeartbeatData:
    device_id: str
    firmware_version: str
    wifi_connected: bool
    fpga_connected: bool
    running_fpga_version: str | None = None
    fpga_board: str | None = None
    fpga_family: str | None = None
    fpga_part: str | None = None


@dataclass(frozen=True)
class IdentifyData:
    family: str
    part: str
    protocol_version: str
    board: str | None = None
    board_id: str | None = None
    fpga_id: str | None = None
    hw_revision: str | None = None
    design_version: str | None = None


@dataclass(frozen=True)
class HeartbeatResult:
    status: str
    last_seen: datetime


@dataclass(frozen=True)
class IdentifyResult:
    device_id: str
    identity_status: str
    recorded_at: datetime


async def authenticate_device(
    repo: DeviceCommRepository, conn: Any, *, credential_hash: str, claimed_device_id: str
) -> DeviceIdentity:
    """Resolve the credential AND require it to belong to the device the request names.

    Shared by heartbeat, identify and the command endpoints. Every failure mode (unknown
    credential, credential of another device, deleted project) raises the same error."""
    device = await repo.authenticate(conn, credential_hash=credential_hash)
    if (
        device is None
        or not hashes_equal(device.credential_hash, credential_hash)
        or not public_ids_equal(device.public_id, claimed_device_id)
    ):
        raise InvalidDeviceCredentialError()
    return device


class DeviceCommService:
    def __init__(self, db: "Database", repository: DeviceCommRepository) -> None:
        self._db = db
        self._repo = repository

    async def authenticate(self, conn: Any, *, credential_hash: str, claimed_device_id: str) -> DeviceIdentity:
        return await authenticate_device(
            self._repo, conn, credential_hash=credential_hash, claimed_device_id=claimed_device_id
        )

    async def heartbeat(self, *, credential_hash: str, data: HeartbeatData) -> HeartbeatResult:
        async with self._db.transaction() as conn:
            device = await self.authenticate(
                conn, credential_hash=credential_hash, claimed_device_id=data.device_id
            )

            identity: HeartbeatIdentity | None = None
            if data.fpga_connected and data.fpga_board is not None:
                # The schema guarantees board, family and part arrive together.
                assert data.fpga_family is not None and data.fpga_part is not None
                identity = HeartbeatIdentity(
                    board=data.fpga_board,
                    family=data.fpga_family,
                    part=data.fpga_part,
                    status=evaluate_identity(
                        declared_board=device.declared_board,
                        declared_family=device.declared_family,
                        declared_part=device.declared_part,
                        reported_board=data.fpga_board,
                        reported_family=data.fpga_family,
                        reported_part=data.fpga_part,
                    ),
                )

            last_seen, db_now = await self._repo.record_heartbeat(
                conn,
                device_id=device.id,
                firmware_version=data.firmware_version,
                wifi_connected=data.wifi_connected,
                fpga_connected=data.fpga_connected,
                # A disconnected FPGA has no running version; never keep a stale one.
                running_fpga_version=data.running_fpga_version if data.fpga_connected else None,
                identity=identity,
            )
        return HeartbeatResult(status=compute_status(last_seen, db_now), last_seen=last_seen)

    async def identify(
        self, *, credential_hash: str, device_public_id: str, data: IdentifyData
    ) -> IdentifyResult:
        async with self._db.transaction() as conn:
            device = await self.authenticate(
                conn, credential_hash=credential_hash, claimed_device_id=device_public_id
            )
            status = evaluate_identity(
                declared_board=device.declared_board,
                declared_family=device.declared_family,
                declared_part=device.declared_part,
                reported_board=data.board,
                reported_family=data.family,
                reported_part=data.part,
            )
            recorded_at = await self._repo.record_identity(
                conn,
                device_id=device.id,
                board=data.board,
                family=data.family,
                part=data.part,
                fpga_id=data.fpga_id,
                board_id=data.board_id,
                hw_revision=data.hw_revision,
                design_version=data.design_version,
                protocol_version=data.protocol_version,
                identity_status=status,
            )
        return IdentifyResult(device_id=device.public_id, identity_status=status, recorded_at=recorded_at)
