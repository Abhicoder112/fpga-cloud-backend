import json

import pytest
from fastapi import FastAPI
from fastapi.testclient import TestClient
from pydantic import BaseModel, ConfigDict, Field

from app.errors import (
    InvalidDeviceCredentialError,
    ProjectNotFoundError,
    UnauthenticatedError,
    register_exception_handlers,
)
from app.middleware import RequestContextMiddleware


class Body(BaseModel):
    model_config = ConfigDict(extra="forbid")
    name: str = Field(min_length=1)


def build_app(max_body_bytes: int = 200) -> FastAPI:
    app = FastAPI()
    app.add_middleware(RequestContextMiddleware, max_body_bytes=max_body_bytes, hsts=True)
    register_exception_handlers(app)

    @app.post("/echo")
    def echo(body: Body):
        return {"name": body.name}

    @app.patch("/echo")
    def echo_patch(body: Body):
        return {"name": body.name}

    @app.get("/missing")
    def missing():
        raise ProjectNotFoundError()

    @app.get("/unauth")
    def unauth():
        raise UnauthenticatedError()

    @app.get("/device")
    def device():
        raise InvalidDeviceCredentialError()

    @app.get("/boom")
    def boom():
        raise RuntimeError("secret internal detail")

    return app


@pytest.fixture
def client():
    return TestClient(build_app(), raise_server_exceptions=False)


def assert_envelope(response, status, code):
    assert response.status_code == status, response.text
    body = response.json()
    assert set(body) == {"error", "request_id"}
    assert set(body["error"]) == {"code", "message", "details"}
    assert body["error"]["code"] == code
    assert body["request_id"] == response.headers["X-Request-ID"]
    return body


def test_api_error_uses_envelope(client):
    body = assert_envelope(client.get("/missing"), 404, "project_not_found")
    assert body["error"]["details"] is None


def test_auth_errors_carry_www_authenticate(client):
    assert client.get("/unauth").headers["WWW-Authenticate"] == "Bearer"
    assert client.get("/device").headers["WWW-Authenticate"] == "Device"


def test_unknown_route_and_wrong_method(client):
    assert_envelope(client.get("/nope"), 404, "not_found")
    assert_envelope(client.delete("/echo"), 405, "method_not_allowed")


def test_unexpected_error_is_generic(client):
    response = client.get("/boom")
    body = assert_envelope(response, 500, "internal_error")
    assert "secret internal detail" not in response.text
    assert body["error"]["message"] == "An internal error occurred."


def test_validation_error_never_echoes_input(client):
    response = client.post("/echo", json={"name": "SECRETVALUE", "extra": "SECRETVALUE"})
    body = assert_envelope(response, 422, "validation_error")
    assert "SECRETVALUE" not in response.text
    assert body["error"]["details"]
    for item in body["error"]["details"]:
        assert set(item) == {"loc", "msg", "type"}


def test_request_id_is_echoed_when_valid_and_replaced_when_not(client):
    ok = client.get("/missing", headers={"X-Request-ID": "trace-abc-12345"})
    assert ok.headers["X-Request-ID"] == "trace-abc-12345"
    bad = client.get("/missing", headers={"X-Request-ID": "bad id with spaces!"})
    assert bad.headers["X-Request-ID"] != "bad id with spaces!"
    assert len(bad.headers["X-Request-ID"]) == 36


def test_security_headers_on_success_and_error(client):
    for response in (client.post("/echo", json={"name": "a"}), client.get("/missing")):
        assert response.headers["X-Content-Type-Options"] == "nosniff"
        assert response.headers["Cache-Control"] == "no-store"
        assert response.headers["Referrer-Policy"] == "no-referrer"
        assert "max-age" in response.headers["Strict-Transport-Security"]


def test_oversized_body_is_rejected_before_parsing(client):
    payload = json.dumps({"name": "x" * 500})
    assert_envelope(
        client.post("/echo", content=payload, headers={"Content-Type": "application/json"}),
        413,
        "payload_too_large",
    )
    assert_envelope(
        client.patch("/echo", content=payload, headers={"Content-Type": "application/json"}),
        413,
        "payload_too_large",
    )


def test_chunked_body_without_length_is_refused(client):
    response = client.post(
        "/echo", content=iter([b'{"name":"a"}']), headers={"Content-Type": "application/json"}
    )
    assert_envelope(response, 411, "length_required")


def test_small_body_passes(client):
    response = client.post("/echo", json={"name": "ok"})
    assert response.status_code == 200 and response.json() == {"name": "ok"}
