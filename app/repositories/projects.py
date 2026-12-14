"""SQL for projects. Every statement filters by owner_id and `deleted_at IS NULL`, so one
user can never read or change another user's project and soft-deleted projects are
invisible. Statements use bound parameters only; the one dynamic statement (UPDATE) builds
its column list from a fixed whitelist."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any
from uuid import UUID

from sqlalchemy import text
from sqlalchemy.ext.asyncio import AsyncConnection

from app.repositories.rows import ProjectRow

_SELECT_COLUMNS = """
    CAST(p.id AS text) AS id, p.public_id, p.name, p.description, p.created_at, p.updated_at,
    (SELECT count(*) FROM fpga_cloud.devices d WHERE d.project_id = p.id) AS device_count
"""

_UPDATABLE_COLUMNS = frozenset({"name", "description"})


def build_update_sql(changes: Mapping[str, Any]) -> str:
    """UPDATE statement for the supplied changes. Pure function (unit-tested)."""
    if not changes:
        raise ValueError("no changes supplied")
    unknown = set(changes) - _UPDATABLE_COLUMNS
    if unknown:
        raise ValueError(f"columns cannot be updated: {sorted(unknown)}")
    assignments = ", ".join(f"{column} = :{column}" for column in sorted(changes))
    return (
        f"UPDATE fpga_cloud.projects SET {assignments} "
        "WHERE public_id = :public_id AND owner_id = :owner_id AND deleted_at IS NULL "
        "RETURNING id"
    )


def _to_row(mapping: Mapping[str, Any]) -> ProjectRow:
    return ProjectRow(
        id=mapping["id"],
        public_id=mapping["public_id"],
        name=mapping["name"],
        description=mapping["description"],
        device_count=int(mapping["device_count"]),
        created_at=mapping["created_at"],
        updated_at=mapping["updated_at"],
    )


class SqlProjectRepository:
    async def create(
        self, conn: AsyncConnection, *, owner_id: str, name: str, description: str | None
    ) -> ProjectRow:
        result = await conn.execute(
            text(
                """
                WITH inserted AS (
                    INSERT INTO fpga_cloud.projects (owner_id, name, description)
                    VALUES (:owner_id, :name, :description)
                    RETURNING CAST(id AS text) AS id, public_id, name, description, created_at, updated_at
                )
                SELECT inserted.*, 0 AS device_count FROM inserted
                """
            ),
            {"owner_id": UUID(owner_id), "name": name, "description": description},
        )
        return _to_row(result.mappings().one())

    async def list_for_owner(
        self, conn: AsyncConnection, *, owner_id: str, limit: int, offset: int
    ) -> tuple[list[ProjectRow], int]:
        owner = UUID(owner_id)
        total = (
            await conn.execute(
                text(
                    "SELECT count(*) FROM fpga_cloud.projects "
                    "WHERE owner_id = :owner_id AND deleted_at IS NULL"
                ),
                {"owner_id": owner},
            )
        ).scalar_one()
        result = await conn.execute(
            text(
                f"""
                SELECT {_SELECT_COLUMNS}
                FROM fpga_cloud.projects p
                WHERE p.owner_id = :owner_id AND p.deleted_at IS NULL
                ORDER BY p.created_at DESC, p.id DESC
                LIMIT :limit OFFSET :offset
                """
            ),
            {"owner_id": owner, "limit": limit, "offset": offset},
        )
        return [_to_row(m) for m in result.mappings().all()], int(total)

    async def get(self, conn: AsyncConnection, *, owner_id: str, public_id: str) -> ProjectRow | None:
        result = await conn.execute(
            text(
                f"""
                SELECT {_SELECT_COLUMNS}
                FROM fpga_cloud.projects p
                WHERE p.public_id = :public_id AND p.owner_id = :owner_id AND p.deleted_at IS NULL
                """
            ),
            {"public_id": public_id, "owner_id": UUID(owner_id)},
        )
        mapping = result.mappings().first()
        return _to_row(mapping) if mapping else None

    async def update(
        self, conn: AsyncConnection, *, owner_id: str, public_id: str, changes: Mapping[str, Any]
    ) -> ProjectRow | None:
        params: dict[str, Any] = {**changes, "public_id": public_id, "owner_id": UUID(owner_id)}
        updated = (await conn.execute(text(build_update_sql(changes)), params)).first()
        if updated is None:
            return None
        return await self.get(conn, owner_id=owner_id, public_id=public_id)

    async def soft_delete(self, conn: AsyncConnection, *, owner_id: str, public_id: str) -> bool:
        result = await conn.execute(
            text(
                "UPDATE fpga_cloud.projects SET deleted_at = now() "
                "WHERE public_id = :public_id AND owner_id = :owner_id AND deleted_at IS NULL "
                "RETURNING id"
            ),
            {"public_id": public_id, "owner_id": UUID(owner_id)},
        )
        return result.first() is not None
