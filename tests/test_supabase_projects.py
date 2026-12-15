"""Phase 1: users + projects through a mocked Supabase data API (no network)."""
from __future__ import annotations

import json
from datetime import datetime, timezone

import httpx
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.core.jwt_verifier import VerifiedUser
from app.main import create_app
from app.supabase.client import SupabaseGateway

OWNER = "c3a2f6a0-1d46-4a8d-8f0a-5b7f7b1d2a90"
ROW = {
    "id": "0b8d3f0e-3c5a-4c2e-9a77-1f4a6d2b9e11",
    "project_code": "PRJ-000001",
    "name": "Lab",
    "description": None,
    "created_at": "2026-12-15T10:00:00.123456+00:00",
    "updated_at": "2026-12-15T10:00:00+00:00",
    "devices": [{"count": 2}],
}


class FakeVerifier:
    async def verify(self, token: str) -> VerifiedUser:
        if token != "user-jwt":
            raise AssertionError("unexpected token")
        return VerifiedUser(id=OWNER, email="a@b.c", role="authenticated",
                            expires_at=datetime(2030, 1, 1, tzinfo=timezone.utc))


def make_client(handler):
    settings = Settings(
        _env_file=None, app_env="test", supabase_url="https://x.supabase.co",
        supabase_anon_key="anon-public-key", cors_origins="http://localhost:3000",
    )
    gateway = SupabaseGateway(settings, transport=httpx.MockTransport(handler))
    app = create_app(settings, supabase=gateway, jwt_verifier=FakeVerifier())
    return TestClient(app)


AUTH = {"Authorization": "Bearer user-jwt"}


def test_list_forwards_user_token_and_reads_total():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["headers"] = request.headers
        seen["url"] = str(request.url)
        return httpx.Response(200, json=[ROW], headers={"content-range": "0-0/1"})

    r = make_client(handler).get("/api/v1/projects", headers=AUTH)
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["total"] == 1 and body["items"][0]["project_id"] == "PRJ-000001"
    assert body["items"][0]["device_count"] == 2
    assert seen["headers"]["authorization"] == "Bearer user-jwt"
    assert seen["headers"]["apikey"] == "anon-public-key"
    assert f"owner_id=eq.{OWNER}" in seen["url"]


def test_missing_token_is_401_without_calling_supabase():
    def handler(request):  # pragma: no cover
        raise AssertionError("must not be called")
    assert make_client(handler).get("/api/v1/projects").status_code == 401


def test_get_missing_project_is_404():
    r = make_client(lambda req: httpx.Response(200, json=[])).get("/api/v1/projects/PRJ-000009", headers=AUTH)
    assert r.status_code == 404 and r.json()["error"]["code"] == "project_not_found"


def test_create_sends_only_name_and_description():
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["body"] = json.loads(request.content)
        return httpx.Response(201, json=[ROW])

    r = make_client(handler).post("/api/v1/projects", json={"name": "Lab"}, headers=AUTH)
    assert r.status_code == 201, r.text
    assert seen["body"] == {"name": "Lab", "description": None}


def test_delete_not_found_and_found():
    assert make_client(lambda q: httpx.Response(200, json=[])).delete("/api/v1/projects/PRJ-000001", headers=AUTH).status_code == 404
    assert make_client(lambda q: httpx.Response(200, json=[{"id": ROW["id"]}])).delete("/api/v1/projects/PRJ-000001", headers=AUTH).status_code == 204


def test_postgres_errors_map_to_envelope():
    def h403(q): return httpx.Response(403, json={"code": "42501", "message": "permission denied for table x"})
    def h503(q): return httpx.Response(503, text="down")
    assert make_client(h403).get("/api/v1/projects", headers=AUTH).status_code == 403
    r = make_client(h503).get("/api/v1/projects", headers=AUTH)
    assert r.status_code == 503 and r.json()["error"]["code"] == "database_unavailable"


def test_users_me_needs_no_database():
    def handler(q):  # pragma: no cover
        raise AssertionError("must not be called")
    r = make_client(handler).get("/api/v1/users/me", headers=AUTH)
    assert r.status_code == 200 and r.json()["id"] == OWNER
