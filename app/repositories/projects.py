"""Projects through Supabase PostgREST with the caller's own token.

Row-level security (policies projects_*_own) scopes every call to the caller; the explicit
owner_id filter below is defence in depth. `project_code` (PRJ-000001) is the public ID.
"""

from __future__ import annotations

from collections.abc import Mapping
from datetime import datetime
from typing import Any

from app.repositories.rows import ProjectRow
from app.supabase.client import SupabaseGateway

_SELECT = "id,project_code,name,description,created_at,updated_at,devices(count)"
_UPDATABLE_COLUMNS = frozenset({"name", "description"})


def _ts(value: str) -> datetime:
    return datetime.fromisoformat(value.replace("Z", "+00:00"))


def to_project_row(item: Mapping[str, Any]) -> ProjectRow:
    embedded = item.get("devices") or []
    count = int(embedded[0]["count"]) if embedded else 0
    return ProjectRow(
        id=item["id"],
        public_id=item["project_code"],
        name=item["name"],
        description=item.get("description"),
        device_count=count,
        created_at=_ts(item["created_at"]),
        updated_at=_ts(item["updated_at"]),
    )


def _total_from_content_range(value: str | None, fallback: int) -> int:
    # PostgREST: "0-24/57" or "*/0"
    if value and "/" in value:
        tail = value.rsplit("/", 1)[1]
        if tail.isdigit():
            return int(tail)
    return fallback


class SupabaseProjectRepository:
    def __init__(self, gateway: SupabaseGateway) -> None:
        self._gw = gateway

    async def create(self, token: str, *, name: str, description: str | None) -> ProjectRow:
        response = await self._gw.user_request(
            token,
            "POST",
            "projects",
            params={"select": _SELECT},
            json={"name": name, "description": description},
            prefer="return=representation",
        )
        return to_project_row(response.json()[0])

    async def list_for_owner(
        self, token: str, *, owner_id: str, limit: int, offset: int
    ) -> tuple[list[ProjectRow], int]:
        response = await self._gw.user_request(
            token,
            "GET",
            "projects",
            params={
                "select": _SELECT,
                "owner_id": f"eq.{owner_id}",
                "order": "created_at.desc,id.desc",
                "limit": str(limit),
                "offset": str(offset),
            },
            prefer="count=exact",
        )
        rows = [to_project_row(item) for item in response.json()]
        total = _total_from_content_range(response.headers.get("content-range"), offset + len(rows))
        return rows, total

    async def get(self, token: str, *, owner_id: str, public_id: str) -> ProjectRow | None:
        response = await self._gw.user_request(
            token,
            "GET",
            "projects",
            params={"select": _SELECT, "project_code": f"eq.{public_id}", "owner_id": f"eq.{owner_id}"},
        )
        items = response.json()
        return to_project_row(items[0]) if items else None

    async def update(
        self, token: str, *, owner_id: str, public_id: str, changes: Mapping[str, Any]
    ) -> ProjectRow | None:
        unknown = set(changes) - _UPDATABLE_COLUMNS
        if unknown:
            raise ValueError(f"columns cannot be updated: {sorted(unknown)}")
        response = await self._gw.user_request(
            token,
            "PATCH",
            "projects",
            params={"select": _SELECT, "project_code": f"eq.{public_id}", "owner_id": f"eq.{owner_id}"},
            json=dict(changes),
            prefer="return=representation",
        )
        items = response.json()
        return to_project_row(items[0]) if items else None

    async def delete(self, token: str, *, owner_id: str, public_id: str) -> bool:
        response = await self._gw.user_request(
            token,
            "DELETE",
            "projects",
            params={"project_code": f"eq.{public_id}", "owner_id": f"eq.{owner_id}", "select": "id"},
            prefer="return=representation",
        )
        return bool(response.json())
