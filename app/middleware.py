"""Pure-ASGI middleware: request IDs, request-size guard and security headers."""

from __future__ import annotations

import re
import uuid

from starlette.datastructures import MutableHeaders
from starlette.responses import JSONResponse
from starlette.types import ASGIApp, Message, Receive, Scope, Send

from app.errors import error_response

_REQUEST_ID_RE = re.compile(r"^[A-Za-z0-9._-]{8,64}$")
_BODY_METHODS = frozenset({"POST", "PUT", "PATCH"})


class RequestContextMiddleware:
    """Assigns a request ID, enforces the body-size limit and adds response headers.

    Size enforcement relies on Content-Length. Bodies sent with chunked transfer
    encoding and no Content-Length are refused with 411 rather than streamed, because
    a limit that cannot be enforced before parsing is not a limit.
    """

    def __init__(self, app: ASGIApp, *, max_body_bytes: int, hsts: bool = False) -> None:
        self.app = app
        self.max_body_bytes = max_body_bytes
        self.hsts = hsts

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return

        request_id = self._request_id(scope)
        scope.setdefault("state", {})["request_id"] = request_id

        async def send_with_headers(message: Message) -> None:
            if message["type"] == "http.response.start":
                headers = MutableHeaders(scope=message)
                headers["X-Request-ID"] = request_id
                headers.setdefault("X-Content-Type-Options", "nosniff")
                headers.setdefault("Referrer-Policy", "no-referrer")
                headers.setdefault("Cache-Control", "no-store")
                if self.hsts:
                    headers.setdefault("Strict-Transport-Security", "max-age=31536000; includeSubDomains")
            await send(message)

        rejection = self._check_body_headers(scope, request_id)
        if rejection is not None:
            await rejection(scope, receive, send_with_headers)
            return

        await self.app(scope, receive, send_with_headers)

    @staticmethod
    def _request_id(scope: Scope) -> str:
        for name, value in scope.get("headers", []):
            if name == b"x-request-id":
                candidate = value.decode("latin-1")
                if _REQUEST_ID_RE.match(candidate):
                    return candidate
                break
        return str(uuid.uuid4())

    def _check_body_headers(self, scope: Scope, request_id: str) -> JSONResponse | None:
        if scope.get("method") not in _BODY_METHODS:
            return None

        content_length: bytes | None = None
        has_transfer_encoding = False
        for name, value in scope.get("headers", []):
            if name == b"content-length":
                content_length = value
            elif name == b"transfer-encoding":
                has_transfer_encoding = True

        if content_length is not None:
            if not content_length.isdigit():
                return error_response(
                    request_id=request_id,
                    status_code=400,
                    code="bad_request",
                    message="Invalid Content-Length header.",
                )
            if int(content_length) > self.max_body_bytes:
                return error_response(
                    request_id=request_id,
                    status_code=413,
                    code="payload_too_large",
                    message="The request body is too large.",
                )
            return None

        if has_transfer_encoding:
            return error_response(
                request_id=request_id,
                status_code=411,
                code="length_required",
                message="A Content-Length header is required.",
            )
        return None
