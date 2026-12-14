"""Device registration and user-facing reads. Pure Python: database and repository are
injected, so the logic is testable without PostgreSQL."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime
from typing import TYPE_CHECKING, Any, Protocol

from app.core.security import generate_device_credential, hash_device_credential
from app.errors import DeviceNotFoundError, ProjectNotFoundError, ValidationFailedError
from app.repositories.rows import DeviceRow
from app.services.hardware_catalog import HardwareSelectionError, resolve_declared_hardware

if TYPE_CHECKING:
    from app.db.session import Database


class DeviceRepository(Protocol):
    async def project_exists(self, conn: Any, *, owner_id: str, project_public_id: str) -> bool: ...

    async def create(
        self,
        conn: Any,
        *,
        owner_id: str,
        project_public_id: str,
        name: str,
        description: str | None,
        esp32_model: str,
        declared_board: str,
        declared_family: str,
        declared_part: str,
        credential_hash: str,
    ) -> tuple[DeviceRow, datetime] | None: ...

    async def list_for_owner(
        self, conn: Any, *, owner_id: str, limit: int, offset: int, project_public_id: str | None = None
    ) -> tuple[list[DeviceRow], int]: ...

    async def get(self, conn: Any, *, owner_id: str, device_public_id: str) -> DeviceRow | None: ...

    async def count_open_commands(self, conn: Any, *, owner_id: str, device_public_id: str) -> int: ...


@dataclass(frozen=True)
class RegisteredDevice:
    device: DeviceRow
    credential: str  # raw value: exists only in memory and in the one registration response
    credential_issued_at: datetime


class DeviceService:
    def __init__(self, db: "Database", repository: DeviceRepository) -> None:
        self._db = db
        self._repo = repository

    async def register(
        self,
        *,
        owner_id: str,
        project_public_id: str,
        name: str,
        description: str | None,
        esp32_model: str,
        fpga_board: str,
        fpga_family: str | None,
        fpga_part: str | None,
    ) -> RegisteredDevice:
        try:
            board = resolve_declared_hardware(
                esp32_model=esp32_model, fpga_board=fpga_board, fpga_family=fpga_family, fpga_part=fpga_part
            )
        except HardwareSelectionError as exc:
            raise ValidationFailedError(exc.errors) from exc

        credential = generate_device_credential()
        async with self._db.transaction() as conn:
            created = await self._repo.create(
                conn,
                owner_id=owner_id,
                project_public_id=project_public_id,
                name=name,
                description=description,
                esp32_model=esp32_model,
                declared_board=board.board,
                declared_family=board.family,
                declared_part=board.part,
                credential_hash=hash_device_credential(credential),
            )
        if created is None:
            raise ProjectNotFoundError()
        device, issued_at = created
        return RegisteredDevice(device=device, credential=credential, credential_issued_at=issued_at)

    async def list_for_project(
        self, *, owner_id: str, project_public_id: str, limit: int, offset: int
    ) -> tuple[list[DeviceRow], int]:
        async with self._db.transaction() as conn:
            # An empty project must still be distinguishable from a missing/foreign one.
            if not await self._repo.project_exists(conn, owner_id=owner_id, project_public_id=project_public_id):
                raise ProjectNotFoundError()
            return await self._repo.list_for_owner(
                conn, owner_id=owner_id, limit=limit, offset=offset, project_public_id=project_public_id
            )

    async def list_all(self, *, owner_id: str, limit: int, offset: int) -> tuple[list[DeviceRow], int]:
        async with self._db.transaction() as conn:
            return await self._repo.list_for_owner(conn, owner_id=owner_id, limit=limit, offset=offset)

    async def get(self, *, owner_id: str, device_public_id: str) -> DeviceRow:
        async with self._db.transaction() as conn:
            row = await self._repo.get(conn, owner_id=owner_id, device_public_id=device_public_id)
        if row is None:
            raise DeviceNotFoundError()
        return row

    async def get_status(self, *, owner_id: str, device_public_id: str) -> tuple[DeviceRow, int]:
        """The device plus the number of commands still pending or leased."""
        async with self._db.transaction() as conn:
            row = await self._repo.get(conn, owner_id=owner_id, device_public_id=device_public_id)
            if row is None:
                raise DeviceNotFoundError()
            pending = await self._repo.count_open_commands(
                conn, owner_id=owner_id, device_public_id=device_public_id
            )
        return row, pending
