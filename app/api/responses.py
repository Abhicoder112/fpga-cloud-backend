"""OpenAPI response declarations reused by routers."""

from __future__ import annotations

from typing import Any

from app.schemas.common import ErrorResponse

USER_AUTH_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {"model": ErrorResponse, "description": "Missing, invalid or expired access token"},
    403: {"model": ErrorResponse, "description": "Anonymous users are not allowed"},
    503: {"model": ErrorResponse, "description": "Token verification or database temporarily unavailable"},
}

DEVICE_AUTH_RESPONSES: dict[int | str, dict[str, Any]] = {
    401: {
        "model": ErrorResponse,
        "description": "Missing, malformed or unknown device credential, credential not valid for this "
        "device, or the device's project was deleted (always the same message)",
    },
    422: {"model": ErrorResponse, "description": "Request body failed validation"},
    503: {"model": ErrorResponse, "description": "Database temporarily unavailable"},
}
