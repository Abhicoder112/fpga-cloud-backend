"""HTTP-level tests for Part 2 using injected fakes (no database, no network)."""

import re

import pytest
from fastapi.testclient import TestClient

from app.core.jwt_verifier import VerifiedUser
from app.errors import (
    DatabaseUnavailableError,
    ForbiddenError,
    InvalidTokenError,
    TokenExpiredError,
)
from app.main import create_app
from datetime import datetime, timezone

USER_ID = "c3a2f6a0-1d46-4a8d-8f0a-5b7f7b1d2a90"
Z_TIMESTAMP = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


class FakeDb:
    def __init__(self, fail=False):
        self.fail = fail

    async def ping(self):
        if self.fail:
            raise DatabaseUnavailableError()

    async def startup_checks(self):
        pass

    async def dispose(self):
        pass


class FakeVerifier:
    async def verify(self, token):
        if token == "good":
            return VerifiedUser(
                id=USER_ID, email="student@example.edu", role="authenticated",
                expires_at=datetime(2026, 12, 10, 13, 0, 0, 123456, tzinfo=timezone.utc),
            )
        if token == "expired":
            raise TokenExpiredError()
        if token == "anon":
            raise ForbiddenError("Anonymous users are not allowed.")
        raise InvalidTokenError()


def build(make_settings, db=None, **settings):
    app = create_app(
        make_settings(cors_origins="http://localhost:3000", **settings),
        db=db or FakeDb(),
        jwt_verifier=FakeVerifier(),
        run_startup_checks=False,
    )
    return TestClient(app, raise_server_exceptions=False)


@pytest.fixture
def client(make_settings):
    return build(make_settings)


def auth(token="good"):
    return {"Authorization": f"Bearer {token}"}


def test_health_is_public_and_matches_spec(client):
    response = client.get("/health")
    body = response.json()
    assert response.status_code == 200
    assert set(body) == {"status", "version", "time"} and body["status"] == "ok"
    assert Z_TIMESTAMP.match(body["time"])


def test_ready_reports_database_state(make_settings):
    ok = build(make_settings).get("/health/ready")
    assert ok.status_code == 200 and ok.json()["database"] == "ok"
    down = build(make_settings, db=FakeDb(fail=True)).get("/health/ready")
    assert down.status_code == 503 and down.json()["error"]["code"] == "database_unavailable"


def test_users_me_requires_a_bearer_token(client):
    for headers in [{}, {"Authorization": "Basic abc"}, {"Authorization": "Bearer"}, {"Authorization": "Device dc_x"}]:
        response = client.get("/api/v1/users/me", headers=headers)
        assert response.status_code == 401, headers
        assert response.json()["error"]["code"] == "unauthenticated"
        assert response.headers["WWW-Authenticate"] == "Bearer"


def test_users_me_success_matches_spec(client):
    response = client.get("/api/v1/users/me", headers=auth())
    body = response.json()
    assert response.status_code == 200
    assert set(body) == {"id", "email", "role", "token_expires_at"}
    assert body["id"] == USER_ID and body["role"] == "authenticated"
    assert body["token_expires_at"] == "2026-12-10T13:00:00Z"  # whole seconds, Z suffix


def test_users_me_error_mapping(client):
    cases = [("expired", 401, "token_expired"), ("garbage", 401, "invalid_token"), ("anon", 403, "forbidden")]
    for token, status, code in cases:
        response = client.get("/api/v1/users/me", headers=auth(token))
        assert response.status_code == status and response.json()["error"]["code"] == code
        assert response.json()["request_id"] == response.headers["X-Request-ID"]


def test_system_info_requires_auth_and_matches_spec(client):
    assert client.get("/api/v1/system/info").status_code == 401
    response = client.get("/api/v1/system/info", headers=auth())
    body = response.json()
    assert response.status_code == 200
    assert set(body) == {
        "name", "version", "api_version", "environment", "server_time", "heartbeat_interval_seconds",
        "online_threshold_seconds", "command", "supported_hardware",
    }
    assert body["api_version"] == "v1" and body["environment"] == "test"
    assert body["heartbeat_interval_seconds"] == 30 and body["online_threshold_seconds"] == 90
    assert body["command"] == {"lease_seconds": 60, "max_attempts": 3}
    assert body["supported_hardware"] == {
        "esp32_models": ["ESP32"],
        "fpga_boards": [{"board": "RealDigital Boolean", "family": "Spartan-7", "part": "XC7S50"}],
    }
    assert Z_TIMESTAMP.match(body["server_time"])


def test_unknown_route_uses_error_envelope(client):
    response = client.get("/api/v1/nope", headers=auth())
    assert response.status_code == 404 and response.json()["error"]["code"] == "not_found"


def test_openapi_documents_part2_endpoints_and_security(client):
    spec = client.get("/openapi.json").json()
    assert {"/health", "/health/ready", "/api/v1/users/me", "/api/v1/system/info"} <= set(spec["paths"])
    assert "SupabaseUserToken" in spec["components"]["securitySchemes"]
    assert client.get("/docs").status_code == 200


def test_docs_can_be_disabled(make_settings):
    off = build(make_settings, enable_docs=False)
    for path in ["/docs", "/redoc", "/openapi.json"]:
        assert off.get(path).status_code == 404


def test_cors_allows_only_configured_origin(client):
    preflight = {"Access-Control-Request-Method": "GET", "Access-Control-Request-Headers": "authorization"}
    allowed = client.options("/api/v1/users/me", headers={"Origin": "http://localhost:3000", **preflight})
    assert allowed.status_code == 200
    assert allowed.headers["access-control-allow-origin"] == "http://localhost:3000"
    assert "access-control-allow-credentials" not in allowed.headers
    denied = client.options("/api/v1/users/me", headers={"Origin": "https://evil.example", **preflight})
    assert denied.status_code == 400 and "access-control-allow-origin" not in denied.headers
