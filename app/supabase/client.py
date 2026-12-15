"""Thin async client for Supabase PostgREST (the data API).

User-scoped calls send the caller's own Supabase access token, so Postgres row-level
security decides what the caller may see: the backend never impersonates a user and never
needs the database password. The service-role key is not used here (it is only needed for
device and maintenance functions, added in a later phase).
"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from app.config import Settings
from app.errors import (
    ApiError,
    BadRequestError,
    ConflictError,
    DatabaseUnavailableError,
    ForbiddenError,
    InvalidTokenError,
    NotFoundError,
)

logger = logging.getLogger("fpga_cloud.supabase")

_PREFIX = "FPGA_CLOUD:"


def map_postgrest_error(response: httpx.Response) -> ApiError:
    """Translate a PostgREST error response into the backend's error envelope.

    SQLSTATE meanings come from documentation/database/fastapi-integration.md section 5.
    Raw database messages are never forwarded; only the FPGA_CLOUD:<code> marker is used.
    """
    if response.status_code >= 500:
        logger.error("Supabase data API returned %s", response.status_code)
        return DatabaseUnavailableError()
    try:
        body = response.json()
    except ValueError:
        body = {}
    if not isinstance(body, dict):
        body = {}
    sqlstate = str(body.get("code") or "")
    message = str(body.get("message") or "")
    marker = message[len(_PREFIX):].split()[0].strip(":,.") if message.startswith(_PREFIX) else None

    if response.status_code == 401 or sqlstate == "28000":
        return InvalidTokenError()
    if sqlstate == "P0002":
        return NotFoundError(code=marker or "not_found")
    if sqlstate == "23505":
        return ConflictError(code=marker or "conflict")
    if sqlstate in {"22023", "23503", "23514", "22P02", "22001"}:
        return BadRequestError("The request was rejected as invalid.", code=marker or "invalid_input")
    if sqlstate == "P0001":
        return ConflictError(code=marker or "rule_violated")
    if sqlstate == "42501" or response.status_code == 403:
        return ForbiddenError()
    if sqlstate.startswith("PGRST") and response.status_code == 406:
        return NotFoundError()
    logger.error("Unmapped data API error: status=%s sqlstate=%s", response.status_code, sqlstate)
    return ApiError("The data service returned an unexpected error.", code="upstream_error")


class SupabaseGateway:
    def __init__(self, settings: Settings, *, transport: httpx.AsyncBaseTransport | None = None) -> None:
        self._anon_key = settings.supabase_anon_key.get_secret_value()
        self._client = httpx.AsyncClient(
            base_url=settings.supabase_url,
            timeout=httpx.Timeout(settings.supabase_request_timeout_seconds),
            follow_redirects=False,
            transport=transport,
        )

    async def user_request(
        self,
        access_token: str,
        method: str,
        table: str,
        *,
        params: dict[str, str] | None = None,
        json: Any = None,
        prefer: str | None = None,
    ) -> httpx.Response:
        headers = {
            "apikey": self._anon_key,
            "Authorization": f"Bearer {access_token}",
            "Accept": "application/json",
        }
        if prefer:
            headers["Prefer"] = prefer
        if json is not None:
            headers["Content-Type"] = "application/json"
        try:
            response = await self._client.request(
                method, f"/rest/v1/{table}", params=params, json=json, headers=headers
            )
        except httpx.HTTPError as exc:
            logger.error("Supabase data API unreachable: %s", type(exc).__name__)
            raise DatabaseUnavailableError() from exc
        if response.status_code >= 400:
            raise map_postgrest_error(response)
        return response

    async def ping(self) -> None:
        """Reachability only: any answer below 500 means PostgREST is up (anon may be refused)."""
        try:
            response = await self._client.get(
                "/rest/v1/hardware_boards", params={"limit": "1"}, headers={"apikey": self._anon_key}
            )
        except httpx.HTTPError as exc:
            raise DatabaseUnavailableError() from exc
        if response.status_code >= 500:
            raise DatabaseUnavailableError()

    async def aclose(self) -> None:
        await self._client.aclose()
