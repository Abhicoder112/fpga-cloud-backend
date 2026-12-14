"""HTTP-level device tests (FastAPI TestClient) with in-memory fakes. Not SQL tests."""

import re

import pytest
from fastapi.testclient import TestClient

from app.api.v1.devices import get_device_service
from app.api.v1.projects import get_project_service
from app.core.security import hash_device_credential
from app.main import create_app
from app.services.devices import DeviceService
from app.services.projects import ProjectService
from tests.fakes import FakeDb, FakeVerifier, InMemoryDeviceRepository, InMemoryProjectRepository

DEVICE = {"name": "Bench Boolean 1", "esp32_model": "ESP32", "fpga_board": "RealDigital Boolean"}


@pytest.fixture
def client(make_settings):
    db = FakeDb()
    projects = InMemoryProjectRepository()
    devices = InMemoryDeviceRepository(projects)
    app = create_app(make_settings(), db=db, jwt_verifier=FakeVerifier(), run_startup_checks=False)
    app.dependency_overrides[get_project_service] = lambda: ProjectService(db, projects)
    app.dependency_overrides[get_device_service] = lambda: DeviceService(db, devices)
    test_client = TestClient(app, raise_server_exceptions=False)
    test_client.devices_repo = devices
    return test_client


def auth(who="alice"):
    return {"Authorization": f"Bearer {who}"}


def make_project(client, who="alice"):
    return client.post("/api/v1/projects", json={"name": "lab"}, headers=auth(who)).json()["project_id"]


def register(client, pid="PRJ-000001", who="alice", **body):
    return client.post(f"/api/v1/projects/{pid}/devices", json={**DEVICE, **body}, headers=auth(who))


def test_register_returns_201_device_and_one_time_credential(client):
    pid = make_project(client)
    response = register(client, pid, description="on the bench")
    body = response.json()
    assert response.status_code == 201
    assert set(body) == {"device", "credential"}
    assert set(body["credential"]) == {"value", "scheme", "issued_at", "shown_once"}
    assert re.fullmatch(r"dc_[A-Za-z0-9_-]{43}", body["credential"]["value"])
    assert body["credential"]["scheme"] == "Device" and body["credential"]["shown_once"] is True
    assert response.headers["Cache-Control"] == "no-store"
    device = body["device"]
    assert set(device) == {
        "id", "device_id", "project_id", "name", "description", "esp32_model", "declared_fpga", "status",
        "last_seen", "firmware_version", "wifi_connected", "fpga_connected", "running_fpga_version",
        "identity_status", "reported_fpga", "created_at", "updated_at",
    }
    assert device["device_id"] == "DEV-000001" and device["project_id"] == pid
    assert device["declared_fpga"] == {"board": "RealDigital Boolean", "family": "Spartan-7", "part": "XC7S50"}
    assert (device["status"], device["last_seen"], device["identity_status"], device["reported_fpga"]) == (
        "unknown", None, "unreported", None)


def test_credential_and_hash_never_appear_in_any_read_response(client):
    pid = make_project(client)
    credential = register(client, pid).json()["credential"]["value"]
    secrets = [credential, hash_device_credential(credential)]
    for path in ["/api/v1/devices/DEV-000001", "/api/v1/devices", f"/api/v1/projects/{pid}/devices", f"/api/v1/projects/{pid}"]:
        text = client.get(path, headers=auth()).text
        assert not any(secret in text for secret in secrets), path


@pytest.mark.parametrize(
    "payload",
    [
        {}, {"name": "x"}, {"name": "x", "esp32_model": "ESP32"}, {"name": "", "esp32_model": "ESP32", "fpga_board": "RealDigital Boolean"},
        {**DEVICE, "credential_hash": "a" * 64}, {**DEVICE, "project_id": "PRJ-000002"}, {**DEVICE, "fpga_board": None},
        {**DEVICE, "name": "bad\x00name"}, {**DEVICE, "esp32_model": "x" * 65},
    ],
)
def test_register_rejects_invalid_bodies(client, payload):
    pid = make_project(client)
    response = client.post(f"/api/v1/projects/{pid}/devices", json=payload, headers=auth())
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_hardware_selection_errors_name_the_field(client):
    pid = make_project(client)
    for override, field in [({"fpga_part": "XC7A35T"}, "fpga_part"), ({"fpga_family": "Artix-7"}, "fpga_family"),
                            ({"fpga_board": "Basys 3"}, "fpga_board"), ({"esp32_model": "ESP8266"}, "esp32_model")]:
        response = register(client, pid, **override)
        assert response.status_code == 422, override
        assert response.json()["error"]["details"][0]["loc"] == ["body", field]
    assert register(client, pid, fpga_family="Spartan-7", fpga_part="XC7S50").status_code == 201


def test_everything_requires_authentication(client):
    for method, path in [("post", "/api/v1/projects/PRJ-000001/devices"), ("get", "/api/v1/projects/PRJ-000001/devices"),
                         ("get", "/api/v1/devices"), ("get", "/api/v1/devices/DEV-000001")]:
        kwargs = {"json": DEVICE} if method == "post" else {}
        response = getattr(client, method)(path, **kwargs)
        assert response.status_code == 401 and response.json()["error"]["code"] == "unauthenticated", path


def test_other_users_cannot_register_list_or_read(client):
    pid = make_project(client)
    register(client, pid)
    assert register(client, pid, who="bob").status_code == 404
    assert client.get(f"/api/v1/projects/{pid}/devices", headers=auth("bob")).status_code == 404
    assert client.get("/api/v1/devices/DEV-000001", headers=auth("bob")).status_code == 404
    assert client.get("/api/v1/devices", headers=auth("bob")).json()["total"] == 0
    assert client.get("/api/v1/devices/DEV-000001", headers=auth()).status_code == 200


def test_foreign_and_missing_resources_are_indistinguishable(client):
    pid = make_project(client)
    register(client, pid)
    theirs = client.get("/api/v1/devices/DEV-000001", headers=auth("bob"))
    missing = client.get("/api/v1/devices/DEV-000777", headers=auth("bob"))
    assert theirs.status_code == missing.status_code == 404 and theirs.json()["error"] == missing.json()["error"]


@pytest.mark.parametrize("bad_id", ["DEV-1", "dev-000001", "PRJ-000001", "heartbeat", "DEV-00000a"])
def test_malformed_device_ids_are_404(client, bad_id):
    response = client.get(f"/api/v1/devices/{bad_id}", headers=auth())
    assert response.status_code == 404


def test_lists_page_and_shape(client):
    pid = make_project(client)
    for i in range(3):
        register(client, pid, name=f"d{i}")
    body = client.get(f"/api/v1/projects/{pid}/devices?limit=2&offset=1", headers=auth()).json()
    assert set(body) == {"items", "total", "limit", "offset"} and body["total"] == 3
    assert [d["name"] for d in body["items"]] == ["d1", "d0"]
    assert client.get("/api/v1/devices?limit=0", headers=auth()).status_code == 422


def test_empty_project_lists_empty_but_missing_project_is_404(client):
    pid = make_project(client)
    assert client.get(f"/api/v1/projects/{pid}/devices", headers=auth()).json()["items"] == []
    assert client.get("/api/v1/projects/PRJ-000099/devices", headers=auth()).status_code == 404
    assert client.get("/api/v1/projects/nonsense/devices", headers=auth()).status_code == 404


def test_project_device_count_and_soft_delete_cascade_visibility(client):
    pid = make_project(client)
    register(client, pid)
    register(client, pid, name="second")
    assert client.get(f"/api/v1/projects/{pid}", headers=auth()).json()["device_count"] == 2
    assert client.delete(f"/api/v1/projects/{pid}", headers=auth()).status_code == 204
    assert client.get("/api/v1/devices/DEV-000001", headers=auth()).status_code == 404
    assert client.get("/api/v1/devices", headers=auth()).json()["total"] == 0
    assert client.get(f"/api/v1/projects/{pid}/devices", headers=auth()).status_code == 404
    assert register(client, pid).status_code == 404


def test_status_is_computed_from_the_database_clock(client):
    from datetime import timedelta

    pid = make_project(client)
    register(client, pid)
    record = client.devices_repo.devices["DEV-000001"]
    now = client.devices_repo.now
    for seconds, expected in [(5, "online"), (90, "online"), (91, "offline")]:
        record["last_seen_at"] = now - timedelta(seconds=seconds)
        body = client.get("/api/v1/devices/DEV-000001", headers=auth()).json()
        assert body["status"] == expected and body["last_seen"].endswith("Z"), seconds


def test_reported_identity_is_exposed_once_present(client):
    pid = make_project(client)
    register(client, pid)
    record = client.devices_repo.devices["DEV-000001"]
    record.update(identity_source="identify", identity_status="matched", fpga_board="RealDigital Boolean",
                  fpga_family="Spartan-7", fpga_part="XC7S50", fpga_id="0x1A2B", fpga_board_id="BOOLEAN-01",
                  fpga_hw_revision="A", fpga_design_version="1.0", fpga_protocol_version="1",
                  identity_reported_at=client.devices_repo.now)
    body = client.get("/api/v1/devices/DEV-000001", headers=auth()).json()
    assert body["identity_status"] == "matched"
    assert body["reported_fpga"]["source"] == "identify" and body["reported_fpga"]["board_id"] == "BOOLEAN-01"
    assert body["reported_fpga"]["reported_at"] == "2026-12-10T12:00:00Z"


def test_openapi_documents_device_routes(client):
    spec = client.get("/openapi.json").json()
    assert set(spec["paths"]["/api/v1/projects/{project_id}/devices"]) == {"get", "post"}
    assert "201" in spec["paths"]["/api/v1/projects/{project_id}/devices"]["post"]["responses"]
    assert set(spec["paths"]["/api/v1/devices/{device_id}"]) == {"get"}
