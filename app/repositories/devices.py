"""SQL for device registration and reads (user-facing). Every statement joins the owning
project and filters `owner_id` and `deleted_at IS NULL`, so a user can only see devices of
their own, non-deleted projects. Device-authenticated statements (heartbeat, identify,
commands) are added in Parts 5 and 6."""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.repositories.rows import DeviceRow

_SELECT = """
    CAST({d}.id AS text) AS id, {d}.public_id AS public_id, {p}.public_id AS project_public_id,
    {d}.name AS name, {d}.description AS description, {d}.esp32_model AS esp32_model,
    {d}.declared_fpga_board AS declared_fpga_board, {d}.declared_fpga_family AS declared_fpga_family,
    {d}.declared_fpga_part AS declared_fpga_part, {d}.last_seen_at AS last_seen_at,
    {d}.firmware_version AS firmware_version, {d}.wifi_connected AS wifi_connected,
    {d}.fpga_connected AS fpga_connected, {d}.running_fpga_version AS running_fpga_version,
    {d}.identity_status AS identity_status, {d}.fpga_board AS fpga_board,
    {d}.fpga_family AS fpga_family, {d}.fpga_part AS fpga_part, {d}.fpga_id AS fpga_id,
    {d}.fpga_board_id AS fpga_board_id, {d}.fpga_hw_revision AS fpga_hw_revision,
    {d}.fpga_design_version AS fpga_design_version, {d}.fpga_protocol_version AS fpga_protocol_version,
    {d}.identity_source AS identity_source, {d}.identity_reported_at AS identity_reported_at,
    {d}.created_at AS created_at, {d}.updated_at AS updated_at, now() AS db_now
"""


def device_select(device_alias: str = "d", project_alias: str = "p") -> str:
    return _SELECT.format(d=device_alias, p=project_alias)


def to_device_row(mapping: Mapping[str, Any]) -> DeviceRow:
    return DeviceRow(
        id=mapping["id"],
        public_id=mapping["public_id"],
        project_public_id=mapping["project_public_id"],
        name=mapping["name"],
        description=mapping["description"],
        esp32_model=mapping["esp32_model"],
        declared_fpga_board=mapping["declared_fpga_board"],
        declared_fpga_family=mapping["declared_fpga_family"],
        declared_fpga_part=mapping["declared_fpga_part"],
        last_seen_at=mapping["last_seen_at"],
        firmware_version=mapping["firmware_version"],
        wifi_connected=mapping["wifi_connected"],
        fpga_connected=mapping["fpga_connected"],
        running_fpga_version=mapping["running_fpga_version"],
        identity_status=mapping["identity_status"],
        fpga_board=mapping["fpga_board"],
        fpga_family=mapping["fpga_family"],
        fpga_part=mapping["fpga_part"],
        fpga_id=mapping["fpga_id"],
        fpga_board_id=mapping["fpga_board_id"],
        fpga_hw_revision=mapping["fpga_hw_revision"],
        fpga_design_version=mapping["fpga_design_version"],
        fpga_protocol_version=mapping["fpga_protocol_version"],
        identity_source=mapping["identity_source"],
        identity_reported_at=mapping["identity_reported_at"],
        created_at=mapping["created_at"],
        updated_at=mapping["updated_at"],
        db_now=mapping["db_now"],
    )


class SqlDeviceRepository:
    async def project_exists(self, conn: AsyncConnection, *, owner_id: str, project_public_id: str) -> bool:
        result = await conn.execute(
            text(
                "SELECT 1 FROM fpga_cloud.projects "
                "WHERE public_id = :project AND owner_id = :owner_id AND deleted_at IS NULL"
            ),
            {"project": project_public_id, "owner_id": UUID(owner_id)},
        )
        return result.first() is not None

    async def create(
        self,
        conn: AsyncConnection,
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
    ) -> tuple[DeviceRow, datetime] | None:
        """Insert a device into the caller's own, non-deleted project in ONE statement.

        The project row is read with FOR SHARE, so a concurrent soft delete of the project
        waits for this transaction instead of racing it. Returns None when the project does
        not exist, is deleted, or belongs to someone else.
        """
        result = await conn.execute(
            text(
                f"""
                WITH target AS (
                    SELECT id, public_id FROM fpga_cloud.projects
                    WHERE public_id = :project AND owner_id = :owner_id AND deleted_at IS NULL
                    FOR SHARE
                ),
                inserted AS (
                    INSERT INTO fpga_cloud.devices
                        (project_id, name, description, esp32_model,
                         declared_fpga_board, declared_fpga_family, declared_fpga_part, credential_hash)
                    SELECT target.id, CAST(:name AS text), CAST(:description AS text), CAST(:esp32_model AS text),
                           CAST(:board AS text), CAST(:family AS text), CAST(:part AS text),
                           CAST(:credential_hash AS text)
                    FROM target
                    RETURNING *
                )
                SELECT {device_select("i", "t")}, i.credential_issued_at AS credential_issued_at
                FROM inserted i JOIN target t ON t.id = i.project_id
                """
            ),
            {
                "project": project_public_id,
                "owner_id": UUID(owner_id),
                "name": name,
                "description": description,
                "esp32_model": esp32_model,
                "board": declared_board,
                "family": declared_family,
                "part": declared_part,
                "credential_hash": credential_hash,
            },
        )
        mapping = result.mappings().first()
        if mapping is None:
            return None
        return to_device_row(mapping), mapping["credential_issued_at"]

    async def list_for_owner(
        self,
        conn: AsyncConnection,
        *,
        owner_id: str,
        limit: int,
        offset: int,
        project_public_id: str | None = None,
    ) -> tuple[list[DeviceRow], int]:
        project_filter = "AND p.public_id = :project" if project_public_id is not None else ""
        params: dict[str, Any] = {"owner_id": UUID(owner_id)}
        if project_public_id is not None:
            params["project"] = project_public_id

        total = (
            await conn.execute(
                text(
                    f"""
                    SELECT count(*) FROM fpga_cloud.devices d
                    JOIN fpga_cloud.projects p ON p.id = d.project_id
                    WHERE p.owner_id = :owner_id AND p.deleted_at IS NULL {project_filter}
                    """
                ),
                params,
            )
        ).scalar_one()
        result = await conn.execute(
            text(
                f"""
                SELECT {device_select()}
                FROM fpga_cloud.devices d
                JOIN fpga_cloud.projects p ON p.id = d.project_id
                WHERE p.owner_id = :owner_id AND p.deleted_at IS NULL {project_filter}
                ORDER BY d.created_at DESC, d.id DESC
                LIMIT :limit OFFSET :offset
                """
            ),
            {**params, "limit": limit, "offset": offset},
        )
        return [to_device_row(m) for m in result.mappings().all()], int(total)

    async def get(self, conn: AsyncConnection, *, owner_id: str, device_public_id: str) -> DeviceRow | None:
        result = await conn.execute(
            text(
                f"""
                SELECT {device_select()}
                FROM fpga_cloud.devices d
                JOIN fpga_cloud.projects p ON p.id = d.project_id
                WHERE d.public_id = :device AND p.owner_id = :owner_id AND p.deleted_at IS NULL
                """
            ),
            {"device": device_public_id, "owner_id": UUID(owner_id)},
        )
        mapping = result.mappings().first()
        return to_device_row(mapping) if mapping else None

    async def count_open_commands(self, conn: AsyncConnection, *, owner_id: str, device_public_id: str) -> int:
        result = await conn.execute(
            text(
                """
                SELECT count(*)
                FROM fpga_cloud.device_commands c
                JOIN fpga_cloud.devices d ON d.id = c.device_id
                JOIN fpga_cloud.projects p ON p.id = d.project_id
                WHERE d.public_id = :device AND p.owner_id = :owner_id AND p.deleted_at IS NULL
                  AND c.status IN ('pending', 'leased')
                """
            ),
            {"device": device_public_id, "owner_id": UUID(owner_id)},
        )
        return int(result.scalar_one())
