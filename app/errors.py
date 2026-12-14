"""Consistent API error responses.

Every non-2xx response uses the envelope documented in
documentation/api/endpoint-schemas.md section 1.1:

    {"error": {"code": ..., "message": ..., "details": ...}, "request_id": ...}
"""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from typing import Any

from fastapi import FastAPI, Request
from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.exceptions import HTTPException as StarletteHTTPException

logger = logging.getLogger("fpga_cloud.errors")

_MAX_VALIDATION_ERRORS = 50


class ApiError(Exception):
    """Base class for errors that map directly to an HTTP response."""

    status_code: int = 500
    code: str = "internal_error"
    default_message: str = "An internal error occurred."
    default_headers: dict[str, str] | None = None

    def __init__(
        self,
        message: str | None = None,
        *,
        code: str | None = None,
        details: list[dict[str, Any]] | None = None,
        headers: dict[str, str] | None = None,
    ) -> None:
        self.message = message or self.default_message
        if code is not None:
            self.code = code
        self.details = details
        self.headers = headers if headers is not None else self.default_headers
        super().__init__(self.message)


class BadRequestError(ApiError):
    status_code = 400
    code = "bad_request"
    default_message = "The request is malformed."


class UnauthenticatedError(ApiError):
    status_code = 401
    code = "unauthenticated"
    default_message = "Authentication is required."
    default_headers = {"WWW-Authenticate": "Bearer"}


class InvalidTokenError(ApiError):
    status_code = 401
    code = "invalid_token"
    default_message = "The access token is invalid."
    default_headers = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


class TokenExpiredError(ApiError):
    status_code = 401
    code = "token_expired"
    default_message = "The access token has expired."
    default_headers = {"WWW-Authenticate": 'Bearer error="invalid_token"'}


class InvalidDeviceCredentialError(ApiError):
    """One generic message for every device-auth failure so IDs cannot be enumerated."""

    status_code = 401
    code = "invalid_device_credential"
    default_message = "Device authentication failed."
    default_headers = {"WWW-Authenticate": "Device"}


class ForbiddenError(ApiError):
    status_code = 403
    code = "forbidden"
    default_message = "You are not allowed to perform this action."


class NotFoundError(ApiError):
    status_code = 404
    code = "not_found"
    default_message = "The requested resource was not found."


class ProjectNotFoundError(NotFoundError):
    code = "project_not_found"
    default_message = "Project not found."


class DeviceNotFoundError(NotFoundError):
    code = "device_not_found"
    default_message = "Device not found."


class CommandNotFoundError(NotFoundError):
    code = "command_not_found"
    default_message = "Command not found."


class ConflictError(ApiError):
    status_code = 409
    code = "conflict"
    default_message = "The request conflicts with the current state."


class CommandStateConflictError(ConflictError):
    code = "command_state_conflict"
    default_message = "The acknowledgment conflicts with the command's current state."


class PayloadTooLargeError(ApiError):
    status_code = 413
    code = "payload_too_large"
    default_message = "The request body is too large."


class ServiceUnavailableError(ApiError):
    status_code = 503
    code = "service_unavailable"
    default_message = "The service is temporarily unavailable."


class AuthUnavailableError(ServiceUnavailableError):
    code = "auth_unavailable"
    default_message = "Token verification is temporarily unavailable."


class DatabaseUnavailableError(ServiceUnavailableError):
    code = "database_unavailable"
    default_message = "The database is temporarily unavailable."


# --- Envelope helpers -----------------------------------------------------------


def request_id_from_scope(scope: Mapping[str, Any]) -> str:
    state = scope.get("state") or {}
    value = state.get("request_id") if isinstance(state, Mapping) else None
    return value if isinstance(value, str) and value else "unknown"


def build_error_body(
    *,
    request_id: str,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
) -> dict[str, Any]:
    return {
        "error": {"code": code, "message": message, "details": details},
        "request_id": request_id,
    }


def error_response(
    *,
    request_id: str,
    status_code: int,
    code: str,
    message: str,
    details: list[dict[str, Any]] | None = None,
    headers: Mapping[str, str] | None = None,
) -> JSONResponse:
    merged: dict[str, str] = {"X-Request-ID": request_id}
    if headers:
        merged.update(headers)
    return JSONResponse(
        status_code=status_code,
        content=build_error_body(request_id=request_id, code=code, message=message, details=details),
        headers=merged,
    )


def sanitize_validation_errors(errors: Sequence[Mapping[str, Any]]) -> list[dict[str, Any]]:
    """Keep only loc/msg/type. Pydantic's 'input' and 'ctx' can echo submitted values."""
    cleaned: list[dict[str, Any]] = []
    for error in list(errors)[:_MAX_VALIDATION_ERRORS]:
        loc = [part if isinstance(part, (str, int)) else str(part) for part in error.get("loc", ())]
        cleaned.append(
            {
                "loc": loc,
                "msg": str(error.get("msg", "Invalid value")),
                "type": str(error.get("type", "value_error")),
            }
        )
    return cleaned


# --- Exception handlers -----------------------------------------------------------


async def _handle_api_error(request: Request, exc: ApiError) -> JSONResponse:
    return error_response(
        request_id=request_id_from_scope(request.scope),
        status_code=exc.status_code,
        code=exc.code,
        message=exc.message,
        details=exc.details,
        headers=exc.headers,
    )


async def _handle_validation_error(request: Request, exc: RequestValidationError) -> JSONResponse:
    return error_response(
        request_id=request_id_from_scope(request.scope),
        status_code=422,
        code="validation_error",
        message="The request failed validation.",
        details=sanitize_validation_errors(exc.errors()),
    )


async def _handle_http_exception(request: Request, exc: StarletteHTTPException) -> JSONResponse:
    if exc.status_code == 404:
        code, message = "not_found", "The requested resource was not found."
    elif exc.status_code == 405:
        code, message = "method_not_allowed", "Method not allowed."
    else:
        code = "http_error"
        message = exc.detail if isinstance(exc.detail, str) else "The request could not be completed."
    return error_response(
        request_id=request_id_from_scope(request.scope),
        status_code=exc.status_code,
        code=code,
        message=message,
        headers=dict(exc.headers) if exc.headers else None,
    )


async def _handle_unexpected(request: Request, exc: Exception) -> JSONResponse:
    request_id = request_id_from_scope(request.scope)
    # Log type and request id only; never the request body, which may hold credentials.
    logger.error(
        "Unhandled %s request_id=%s method=%s path=%s",
        type(exc).__name__,
        request_id,
        request.method,
        request.url.path,
        exc_info=exc,
    )
    return error_response(
        request_id=request_id,
        status_code=500,
        code="internal_error",
        message="An internal error occurred.",
    )


def register_exception_handlers(app: FastAPI) -> None:
    app.add_exception_handler(ApiError, _handle_api_error)  # type: ignore[arg-type]
    app.add_exception_handler(RequestValidationError, _handle_validation_error)  # type: ignore[arg-type]
    app.add_exception_handler(StarletteHTTPException, _handle_http_exception)  # type: ignore[arg-type]
    app.add_exception_handler(Exception, _handle_unexpected)


class ValidationFailedError(ApiError):
    """Business-rule validation failure reported in the standard 422 shape.

    `fields` is a list of (field_name, message); each becomes details[{loc: ["body", field]}].
    """

    status_code = 422
    code = "validation_error"
    default_message = "The request failed validation."

    def __init__(self, fields: Sequence[tuple[str, str]]) -> None:
        details = [{"loc": ["body", name], "msg": message, "type": "value_error"} for name, message in fields]
        super().__init__(details=details)
