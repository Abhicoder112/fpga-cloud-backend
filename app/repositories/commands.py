"""SQL for the device command queue.

Delivery is at-least-once with leases: a poll leases the oldest available command in ONE
statement (`FOR UPDATE SKIP LOCKED`, so concurrent polls cannot receive the same attempt) and a
command that is never acknowledged becomes available again when its lease expires. SQL constants
are module-level so tests can check column grants."""

from __future__ import annotations

import json
from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.repositories.rows import CommandRow

_COLUMNS = """
    CAST({a}id AS text) AS id, {a}command_type AS command_type, {a}payload AS payload, {a}status AS status,
    {a}attempts AS attempts, {a}max_attempts AS max_attempts, {a}lease_expires_at AS lease_expires_at,
    {a}created_at AS created_at
"""

_CLAIM_COLUMNS = _COLUMNS.format(a="c.")
_PLAIN_COLUMNS = _COLUMNS.format(a="")

SWEEP_SQL = """
    UPDATE fpga_cloud.device_commands SET
        status = 'failed',
        completed_at = now(),
        last_error = 'lease expired; max attempts exceeded'
    WHERE device_id = :device_id AND status = 'leased' AND lease_expires_at <= now()
      AND attempts >= max_attempts
"""

# Serialises claims per device. Without it, two concurrent polls could each pass the
# "nothing in flight" check below and lease two different commands. (The service also takes this
# lock when it authenticates the device; taking it here makes the guarantee hold for any caller.)
LOCK_DEVICE_SQL = """
    SELECT 1 FROM fpga_cloud.devices WHERE id = :device_id FOR NO KEY UPDATE
"""

# At most ONE in-flight command per device: nothing is offered while another command of the same
# device is leased and its lease has not expired. An expired lease frees the slot, and the oldest
# available command (usually that same one, as the next attempt) is offered.
CLAIM_SQL = f"""
    WITH next AS (
        SELECT c0.id FROM fpga_cloud.device_commands c0
        WHERE c0.device_id = :device_id AND c0.attempts < c0.max_attempts
          AND ((c0.status = 'pending' AND c0.available_at <= now())
               OR (c0.status = 'leased' AND c0.lease_expires_at <= now()))
          AND NOT EXISTS (
              SELECT 1 FROM fpga_cloud.device_commands o
              WHERE o.device_id = :device_id AND o.status = 'leased' AND o.lease_expires_at > now()
          )
        ORDER BY c0.created_at, c0.id
        LIMIT 1
        FOR UPDATE OF c0 SKIP LOCKED
    )
    UPDATE fpga_cloud.device_commands AS c SET
        status = 'leased',
        attempts = c.attempts + 1,
        leased_at = now(),
        lease_expires_at = now() + CAST(:lease_seconds AS double precision) * interval '1 second'
    FROM next
    WHERE c.id = next.id
    RETURNING {_CLAIM_COLUMNS}
"""

GET_SQL = f"""
    SELECT {_PLAIN_COLUMNS}
    FROM fpga_cloud.device_commands
    WHERE id = :command_id AND device_id = :device_id
    FOR UPDATE
"""

COMPLETE_SQL = """
    UPDATE fpga_cloud.device_commands SET
        status = :status,
        completed_at = now(),
        result = CAST(:result AS jsonb),
        last_error = :last_error
    WHERE id = :id
"""

RETRY_SQL = """
    UPDATE fpga_cloud.device_commands SET
        status = 'pending',
        available_at = now() + CAST(:delay AS double precision) * interval '1 second',
        leased_at = NULL,
        lease_expires_at = NULL,
        result = CAST(:result AS jsonb),
        last_error = :last_error
    WHERE id = :id
"""

ENQUEUE_SQL = """
    INSERT INTO fpga_cloud.device_commands (device_id, command_type, payload, max_attempts)
    SELECT d.id, CAST(:command_type AS text), CAST(:payload AS jsonb), CAST(:max_attempts AS integer)
    FROM fpga_cloud.devices d
    JOIN fpga_cloud.projects p ON p.id = d.project_id
    WHERE d.public_id = :device AND p.deleted_at IS NULL
    RETURNING CAST(id AS text) AS id
"""


def _as_object(value: Any) -> dict:
    """jsonb arrives as str or already-decoded depending on the driver codec; accept both."""
    if isinstance(value, (str, bytes, bytearray)):
        value = json.loads(value)
    return value if isinstance(value, dict) else {}


def to_command_row(mapping: Mapping[str, Any]) -> CommandRow:
    return CommandRow(
        id=mapping["id"],
        command_type=mapping["command_type"],
        payload=_as_object(mapping["payload"]),
        status=mapping["status"],
        attempts=int(mapping["attempts"]),
        max_attempts=int(mapping["max_attempts"]),
        lease_expires_at=mapping["lease_expires_at"],
        created_at=mapping["created_at"],
    )


def _dump(value: dict | None) -> str | None:
    return None if value is None else json.dumps(value, separators=(",", ":"))


class SqlCommandRepository:
    async def expire_exhausted(self, conn: AsyncConnection, *, device_id: str) -> int:
        result = await conn.execute(text(SWEEP_SQL), {"device_id": UUID(device_id)})
        return int(result.rowcount or 0)

    async def claim_next(
        self, conn: AsyncConnection, *, device_id: str, lease_seconds: int
    ) -> CommandRow | None:
        await conn.execute(text(LOCK_DEVICE_SQL), {"device_id": UUID(device_id)})
        result = await conn.execute(
            text(CLAIM_SQL), {"device_id": UUID(device_id), "lease_seconds": float(lease_seconds)}
        )
        mapping = result.mappings().first()
        return to_command_row(mapping) if mapping else None

    async def get_for_device(
        self, conn: AsyncConnection, *, device_id: str, command_id: str
    ) -> CommandRow | None:
        result = await conn.execute(
            text(GET_SQL), {"command_id": UUID(command_id), "device_id": UUID(device_id)}
        )
        mapping = result.mappings().first()
        return to_command_row(mapping) if mapping else None

    async def complete(
        self,
        conn: AsyncConnection,
        *,
        command_id: str,
        status: str,
        result: dict | None,
        last_error: str | None,
    ) -> None:
        await conn.execute(
            text(COMPLETE_SQL),
            {"id": UUID(command_id), "status": status, "result": _dump(result), "last_error": last_error},
        )

    async def schedule_retry(
        self,
        conn: AsyncConnection,
        *,
        command_id: str,
        delay_seconds: int,
        result: dict | None,
        last_error: str | None,
    ) -> None:
        await conn.execute(
            text(RETRY_SQL),
            {
                "id": UUID(command_id),
                "delay": float(delay_seconds),
                "result": _dump(result),
                "last_error": last_error,
            },
        )

    async def enqueue(
        self,
        conn: AsyncConnection,
        *,
        device_public_id: str,
        command_type: str,
        payload: dict,
        max_attempts: int,
    ) -> str | None:
        result = await conn.execute(
            text(ENQUEUE_SQL),
            {
                "device": device_public_id,
                "command_type": command_type,
                "payload": _dump(payload),
                "max_attempts": max_attempts,
            },
        )
        row = result.first()
        return None if row is None else row.id
