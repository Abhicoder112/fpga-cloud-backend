"""SQL for device-authenticated operations.

Authentication and the write happen in ONE transaction: `authenticate` looks the credential
up by its SHA-256 hash (devices in soft-deleted projects never match) and takes a row lock
(`FOR NO KEY UPDATE`, which does not block foreign-key checks from inserting commands), so
concurrent heartbeat/identify calls for the same device are serialised and cannot overwrite
each other's identity status. SQL constants are module-level so tests can check that every
column written is covered by the restricted role's grants.
"""

from __future__ import annotations

from datetime import datetime
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.repositories.rows import DeviceIdentity, HeartbeatIdentity

AUTHENTICATE_SQL = """
    SELECT CAST(d.id AS text) AS id, d.public_id AS public_id, d.credential_hash AS credential_hash,
           d.declared_fpga_board AS declared_board, d.declared_fpga_family AS declared_family,
           d.declared_fpga_part AS declared_part
    FROM fpga_cloud.devices d
    JOIN fpga_cloud.projects p ON p.id = d.project_id
    WHERE d.credential_hash = :credential_hash AND p.deleted_at IS NULL
    FOR NO KEY UPDATE OF d
"""

# SET expressions are all evaluated against the OLD row, so `identity_source IS NULL` below
# means "no identity had been recorded before this heartbeat".
HEARTBEAT_SQL = """
    UPDATE fpga_cloud.devices SET
        first_seen_at = COALESCE(first_seen_at, now()),
        last_seen_at = now(),
        firmware_version = :firmware_version,
        wifi_connected = :wifi_connected,
        fpga_connected = :fpga_connected,
        running_fpga_version = :running_fpga_version
    WHERE id = :id
    RETURNING last_seen_at, now() AS db_now
"""

HEARTBEAT_WITH_IDENTITY_SQL = """
    UPDATE fpga_cloud.devices SET
        first_seen_at = COALESCE(first_seen_at, now()),
        last_seen_at = now(),
        firmware_version = :firmware_version,
        wifi_connected = :wifi_connected,
        fpga_connected = :fpga_connected,
        running_fpga_version = :running_fpga_version,
        fpga_board = :fpga_board,
        fpga_family = :fpga_family,
        fpga_part = :fpga_part,
        identity_status = :identity_status,
        identity_source = COALESCE(identity_source, 'heartbeat'),
        identity_reported_at = CASE WHEN identity_source IS NULL THEN now() ELSE identity_reported_at END
    WHERE id = :id
    RETURNING last_seen_at, now() AS db_now
"""

IDENTIFY_SQL = """
    UPDATE fpga_cloud.devices SET
        fpga_board = :fpga_board,
        fpga_family = :fpga_family,
        fpga_part = :fpga_part,
        fpga_id = :fpga_id,
        fpga_board_id = :board_id,
        fpga_hw_revision = :hw_revision,
        fpga_design_version = :design_version,
        fpga_protocol_version = :protocol_version,
        identity_source = 'identify',
        identity_reported_at = now(),
        identity_status = :identity_status
    WHERE id = :id
    RETURNING identity_reported_at
"""


class SqlDeviceCommRepository:
    async def authenticate(self, conn: AsyncConnection, *, credential_hash: str) -> DeviceIdentity | None:
        result = await conn.execute(text(AUTHENTICATE_SQL), {"credential_hash": credential_hash})
        row = result.mappings().first()
        if row is None:
            return None
        return DeviceIdentity(
            id=row["id"],
            public_id=row["public_id"],
            credential_hash=row["credential_hash"],
            declared_board=row["declared_board"],
            declared_family=row["declared_family"],
            declared_part=row["declared_part"],
        )

    async def record_heartbeat(
        self,
        conn: AsyncConnection,
        *,
        device_id: str,
        firmware_version: str,
        wifi_connected: bool,
        fpga_connected: bool,
        running_fpga_version: str | None,
        identity: HeartbeatIdentity | None,
    ) -> tuple[datetime, datetime]:
        params: dict[str, object] = {
            "id": UUID(device_id),
            "firmware_version": firmware_version,
            "wifi_connected": wifi_connected,
            "fpga_connected": fpga_connected,
            "running_fpga_version": running_fpga_version,
        }
        sql = HEARTBEAT_SQL
        if identity is not None:
            sql = HEARTBEAT_WITH_IDENTITY_SQL
            params.update(
                fpga_board=identity.board,
                fpga_family=identity.family,
                fpga_part=identity.part,
                identity_status=identity.status,
            )
        row = (await conn.execute(text(sql), params)).one()
        return row.last_seen_at, row.db_now

    async def record_identity(
        self,
        conn: AsyncConnection,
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
    ) -> datetime:
        row = (
            await conn.execute(
                text(IDENTIFY_SQL),
                {
                    "id": UUID(device_id),
                    "fpga_board": board,
                    "fpga_family": family,
                    "fpga_part": part,
                    "fpga_id": fpga_id,
                    "board_id": board_id,
                    "hw_revision": hw_revision,
                    "design_version": design_version,
                    "protocol_version": protocol_version,
                    "identity_status": identity_status,
                },
            )
        ).one()
        return row.identity_reported_at
