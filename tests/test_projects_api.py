"""HTTP-level project tests (FastAPI TestClient) with in-memory fakes. Not SQL tests."""

import pytest
from fastapi.testclient import TestClient

from app.api.v1.projects import get_project_service
from app.main import create_app
from app.services.projects import ProjectService
from tests.fakes import FakeDb, FakeVerifier, InMemoryProjectRepository


@pytest.fixture
def repo():
    return InMemoryProjectRepository()


@pytest.fixture
def client(make_settings, repo):
    db = FakeDb()
    app = create_app(make_settings(), db=db, jwt_verifier=FakeVerifier(), run_startup_checks=False)
    app.dependency_overrides[get_project_service] = lambda: ProjectService(db, repo)
    return TestClient(app, raise_server_exceptions=False)


def auth(who="alice"):
    return {"Authorization": f"Bearer {who}"}


def create(client, who="alice", **body):
    return client.post("/api/v1/projects", json={"name": "Teaching lab", **body}, headers=auth(who))


def test_create_returns_201_with_documented_shape(client):
    response = create(client, description="Boolean boards")
    body = response.json()
    assert response.status_code == 201
    assert set(body) == {"id", "project_id", "name", "description", "device_count", "created_at", "updated_at"}
    assert body["project_id"] == "PRJ-000001" and body["device_count"] == 0
    assert body["created_at"].endswith("Z") and "." not in body["created_at"]


def test_create_trims_and_normalises(client):
    body = create(client, name="  Lab  ", description="   ").json()
    assert body["name"] == "Lab" and body["description"] is None


@pytest.mark.parametrize(
    "payload",
    [
        {}, {"name": ""}, {"name": "   "}, {"name": "x" * 101}, {"name": None}, {"name": 5},
        {"name": "ok", "description": "y" * 501}, {"name": "bad\x00name"}, {"name": "new\nline"},
        {"name": "ok", "owner_id": "x"}, {"name": "ok", "project_id": "PRJ-000009"},
    ],
)
def test_create_rejects_invalid_bodies(client, payload):
    response = client.post("/api/v1/projects", json=payload, headers=auth())
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_description_may_contain_newlines(client):
    assert create(client, description="line1\nline2").status_code == 201


def test_endpoints_require_authentication(client):
    for method, path in [("post", "/api/v1/projects"), ("get", "/api/v1/projects"),
                         ("get", "/api/v1/projects/PRJ-000001"), ("patch", "/api/v1/projects/PRJ-000001"),
                         ("delete", "/api/v1/projects/PRJ-000001")]:
        kwargs = {"json": {"name": "x"}} if method in ("post", "patch") else {}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 401, (method, path)
        assert response.json()["error"]["code"] == "unauthenticated"


def test_list_pagination_and_page_shape(client):
    for i in range(3):
        create(client, name=f"p{i}")
    body = client.get("/api/v1/projects?limit=2&offset=1", headers=auth()).json()
    assert set(body) == {"items", "total", "limit", "offset"}
    assert (body["total"], body["limit"], body["offset"]) == (3, 2, 1)
    assert [p["name"] for p in body["items"]] == ["p1", "p0"]


@pytest.mark.parametrize("query", ["limit=0", "limit=101", "limit=abc", "offset=-1", "offset=99999999999"])
def test_list_rejects_bad_pagination(client, query):
    assert client.get(f"/api/v1/projects?{query}", headers=auth()).status_code == 422


def test_users_cannot_see_or_touch_each_others_projects(client):
    create(client, "alice")
    path = "/api/v1/projects/PRJ-000001"
    assert client.get(path, headers=auth("bob")).status_code == 404
    assert client.patch(path, json={"name": "mine now"}, headers=auth("bob")).status_code == 404
    assert client.delete(path, headers=auth("bob")).status_code == 404
    assert client.get("/api/v1/projects", headers=auth("bob")).json()["total"] == 0
    assert client.get(path, headers=auth("alice")).json()["name"] == "Teaching lab"


def test_other_users_project_is_indistinguishable_from_missing(client):
    create(client, "alice")
    theirs = client.get("/api/v1/projects/PRJ-000001", headers=auth("bob"))
    missing = client.get("/api/v1/projects/PRJ-000777", headers=auth("bob"))
    assert theirs.status_code == missing.status_code == 404
    assert theirs.json()["error"] == missing.json()["error"]


@pytest.mark.parametrize("bad_id", ["PRJ-1", "prj-000001", "DEV-000001", "PRJ-00000a", "heartbeat", "PRJ-000001%0A"])
def test_malformed_project_ids_are_404(client, bad_id):
    response = client.get(f"/api/v1/projects/{bad_id}", headers=auth())
    assert response.status_code == 404 and response.json()["error"]["code"] in {"project_not_found", "not_found"}


def test_patch_semantics(client):
    create(client, description="keep me")
    path = "/api/v1/projects/PRJ-000001"
    body = client.patch(path, json={"name": "Renamed"}, headers=auth()).json()
    assert (body["name"], body["description"]) == ("Renamed", "keep me")
    body = client.patch(path, json={"description": None}, headers=auth()).json()
    assert (body["name"], body["description"]) == ("Renamed", None)


@pytest.mark.parametrize("payload", [{}, {"name": None}, {"name": ""}, {"extra": 1}, {"name": "x" * 101}])
def test_patch_rejects_invalid_bodies(client, payload):
    create(client)
    response = client.patch("/api/v1/projects/PRJ-000001", json=payload, headers=auth())
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_delete_is_a_204_soft_delete(client, repo):
    create(client)
    response = client.delete("/api/v1/projects/PRJ-000001", headers=auth())
    assert response.status_code == 204 and response.content == b""
    assert client.get("/api/v1/projects/PRJ-000001", headers=auth()).status_code == 404
    assert client.get("/api/v1/projects", headers=auth()).json()["total"] == 0
    assert client.delete("/api/v1/projects/PRJ-000001", headers=auth()).status_code == 404
    assert client.patch("/api/v1/projects/PRJ-000001", json={"name": "x"}, headers=auth()).status_code == 404
    assert "PRJ-000001" in repo._rows


def test_device_count_is_reported(client, repo):
    create(client)
    repo.device_counts["PRJ-000001"] = 2
    assert client.get("/api/v1/projects/PRJ-000001", headers=auth()).json()["device_count"] == 2


def test_openapi_lists_project_routes_with_documented_statuses(client):
    spec = client.get("/openapi.json").json()
    assert set(spec["paths"]["/api/v1/projects"]) == {"get", "post"}
    assert set(spec["paths"]["/api/v1/projects/{project_id}"]) == {"get", "patch", "delete"}
    assert "201" in spec["paths"]["/api/v1/projects"]["post"]["responses"]
    assert "204" in spec["paths"]["/api/v1/projects/{project_id}"]["delete"]["responses"]
