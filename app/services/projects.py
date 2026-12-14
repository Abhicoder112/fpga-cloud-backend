"""Project business rules. Pure Python: the database and repository are injected, so the
logic can be tested without PostgreSQL."""

from __future__ import annotations

from collections.abc import Mapping
from typing import TYPE_CHECKING, Any, Protocol

from app.errors import BadRequestError, ProjectNotFoundError
from app.repositories.rows import ProjectRow

if TYPE_CHECKING:
    from app.db.session import Database


class ProjectRepository(Protocol):
    async def create(self, conn: Any, *, owner_id: str, name: str, description: str | None) -> ProjectRow: ...

    async def list_for_owner(
        self, conn: Any, *, owner_id: str, limit: int, offset: int
    ) -> tuple[list[ProjectRow], int]: ...

    async def get(self, conn: Any, *, owner_id: str, public_id: str) -> ProjectRow | None: ...

    async def update(
        self, conn: Any, *, owner_id: str, public_id: str, changes: Mapping[str, Any]
    ) -> ProjectRow | None: ...

    async def soft_delete(self, conn: Any, *, owner_id: str, public_id: str) -> bool: ...


class ProjectService:
    def __init__(self, db: "Database", repository: ProjectRepository) -> None:
        self._db = db
        self._repo = repository

    async def create(self, *, owner_id: str, name: str, description: str | None) -> ProjectRow:
        async with self._db.transaction() as conn:
            return await self._repo.create(conn, owner_id=owner_id, name=name, description=description)

    async def list(self, *, owner_id: str, limit: int, offset: int) -> tuple[list[ProjectRow], int]:
        async with self._db.transaction() as conn:
            return await self._repo.list_for_owner(conn, owner_id=owner_id, limit=limit, offset=offset)

    async def get(self, *, owner_id: str, public_id: str) -> ProjectRow:
        async with self._db.transaction() as conn:
            row = await self._repo.get(conn, owner_id=owner_id, public_id=public_id)
        if row is None:
            raise ProjectNotFoundError()
        return row

    async def update(self, *, owner_id: str, public_id: str, changes: Mapping[str, Any]) -> ProjectRow:
        if not changes:
            raise BadRequestError("No changes supplied.")
        async with self._db.transaction() as conn:
            row = await self._repo.update(conn, owner_id=owner_id, public_id=public_id, changes=changes)
        if row is None:
            raise ProjectNotFoundError()
        return row

    async def delete(self, *, owner_id: str, public_id: str) -> None:
        """Soft delete. Devices in the project become unreachable because every device query
        joins on `projects.deleted_at IS NULL`."""
        async with self._db.transaction() as conn:
            deleted = await self._repo.soft_delete(conn, owner_id=owner_id, public_id=public_id)
        if not deleted:
            raise ProjectNotFoundError()
