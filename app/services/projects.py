"""Project business rules. The repository talks to Supabase with the caller's token."""

from __future__ import annotations

from collections.abc import Mapping
from typing import Any

from app.errors import BadRequestError, ProjectNotFoundError
from app.repositories.projects import SupabaseProjectRepository
from app.repositories.rows import ProjectRow


class ProjectService:
    def __init__(self, repository: SupabaseProjectRepository) -> None:
        self._repo = repository

    async def create(self, *, token: str, name: str, description: str | None) -> ProjectRow:
        return await self._repo.create(token, name=name, description=description)

    async def list(self, *, token: str, owner_id: str, limit: int, offset: int) -> tuple[list[ProjectRow], int]:
        return await self._repo.list_for_owner(token, owner_id=owner_id, limit=limit, offset=offset)

    async def get(self, *, token: str, owner_id: str, public_id: str) -> ProjectRow:
        row = await self._repo.get(token, owner_id=owner_id, public_id=public_id)
        if row is None:
            raise ProjectNotFoundError()
        return row

    async def update(self, *, token: str, owner_id: str, public_id: str, changes: Mapping[str, Any]) -> ProjectRow:
        if not changes:
            raise BadRequestError("No changes supplied.")
        row = await self._repo.update(token, owner_id=owner_id, public_id=public_id, changes=changes)
        if row is None:
            raise ProjectNotFoundError()
        return row

    async def delete(self, *, token: str, owner_id: str, public_id: str) -> None:
        if not await self._repo.delete(token, owner_id=owner_id, public_id=public_id):
            raise ProjectNotFoundError()
