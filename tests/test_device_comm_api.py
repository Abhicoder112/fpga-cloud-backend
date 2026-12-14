"""HTTP-level tests for heartbeat, identify and the user status endpoint (FastAPI TestClient,
in-memory fakes). Not SQL tests."""

import re
from datetime import timedelta

import pytest
from fastapi.testclient import TestClient

from app.api.v1.device_comm import get_device_comm_service
from app.api.v1.devices import get_device_service
from app.api.v1.projects import get_project_service
from app.main import create_app
from app.services.device_comm import DeviceCommService
from app.services.devices import DeviceService
from app.services.projects import ProjectService
from tests.fakes import (
    FakeDb, FakeVerifier, InMemoryDeviceCommRepository, InMemoryDeviceRepository, InMemoryProjectRepository,
)

Z = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")


@pytest.fixture
def client(make_settings):
    db = FakeDb()
    projects = InMemoryProjectRepository()
    devices = InMemoryDeviceRepository(projects)
    app = create_app(make_settings(), db=db, jwt_verifier=FakeVerifier(), run_startup_checks=False)
    app.dependency_overrides[get_project_service] = lambda: ProjectService(db, projects)
    app.dependency_overrides[get_device_service] = lambda: DeviceService(db, devices)
    app.dependency_overrides[get_device_comm_service] = lambda: DeviceCommService(db, InMemoryDeviceCommRepository(devices))
    c = TestClient(app, raise_server_exceptions=False)
    c.devices_repo = devices
    return c


def user(who="alice"):
    return {"Authorization": f"Bearer {who}"}


def device_auth(credential):
    return {"Authorization": f"Device {credential}"}


def register(client, name="Bench"):
    pid = client.post("/api/v1/projects", json={"name": "lab"}, headers=user()).json()["project_id"] \
        if not client.get("/api/v1/projects", headers=user()).json()["items"] \
        else client.get("/api/v1/projects", headers=user()).json()["items"][0]["project_id"]
    body = client.post(f"/api/v1/projects/{pid}/devices", headers=user(),
                       json={"name": name, "esp32_model": "ESP32", "fpga_board": "RealDigital Boolean"}).json()
    return body["device"]["device_id"], body["credential"]["value"]


def beat(client, device_id, credential, **overrides):
    body = {"device_id": device_id, "firmware_version": "1.0.0", "wifi_connected": True, "fpga_connected": False}
    body.update(overrides)
    return client.post("/api/v1/devices/heartbeat", json=body, headers=device_auth(credential))


IDENT = {"fpga_board": "RealDigital Boolean", "fpga_family": "Spartan-7", "fpga_part": "XC7S50", "protocol_version": "1"}


# ------------------------------------------------------------------ heartbeat

def test_heartbeat_matches_the_master_brief_contract(client):
    device_id, credential = register(client)
    response = beat(client, device_id, credential, fpga_connected=True, fpga_board="RealDigital Boolean",
                    fpga_family="Spartan-7", fpga_part="XC7S50", running_fpga_version="1.0")
    body = response.json()
    assert response.status_code == 200
    assert set(body) == {"success", "device_status", "last_seen"}
    assert body["success"] is True and body["device_status"] == "online" and Z.match(body["last_seen"])


def test_all_authentication_failures_look_the_same(client):
    device_id, credential = register(client)
    other_id, other_credential = register(client, "Other")
    unknown = "dc_" + "A" * 43
    attempts = [
        {}, {"Authorization": "Bearer alice"}, {"Authorization": f"Basic {credential}"}, {"Authorization": "Device"},
        {"Authorization": "Device dc_short"}, device_auth(unknown), device_auth(other_credential),
    ]
    errors = []
    for headers in attempts:
        response = client.post("/api/v1/devices/heartbeat", headers=headers, json={
            "device_id": device_id, "firmware_version": "1", "wifi_connected": True, "fpga_connected": False})
        assert response.status_code == 401, headers
        assert response.json()["error"]["code"] == "invalid_device_credential"
        assert response.headers["WWW-Authenticate"] == "Device"
        errors.append(response.json()["error"])
    assert all(e == errors[0] for e in errors)
    assert client.devices_repo.devices[device_id].get("last_seen_at") is None


def test_authentication_is_checked_before_body_validation(client):
    response = client.post("/api/v1/devices/heartbeat", json={"nonsense": True})
    assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_device_credential"


def test_user_tokens_and_device_credentials_are_not_interchangeable(client):
    device_id, credential = register(client)
    assert client.post("/api/v1/devices/heartbeat", headers=user(), json={
        "device_id": device_id, "firmware_version": "1", "wifi_connected": True, "fpga_connected": False}).status_code == 401
    on_user_endpoint = client.get("/api/v1/users/me", headers=device_auth(credential))
    assert on_user_endpoint.status_code == 401 and on_user_endpoint.json()["error"]["code"] == "unauthenticated"
    assert client.get("/api/v1/devices", headers=device_auth(credential)).status_code == 401


def test_a_credential_cannot_speak_for_another_device(client):
    a_id, a_cred = register(client, "A")
    b_id, b_cred = register(client, "B")
    assert beat(client, b_id, a_cred).status_code == 401
    assert beat(client, a_id, a_cred).status_code == 200
    assert client.devices_repo.devices[b_id].get("last_seen_at") is None


@pytest.mark.parametrize(
    "overrides",
    [
        {"device_id": "nope"}, {"device_id": "DEV-1"}, {"device_id": 5}, {"firmware_version": ""},
        {"firmware_version": "x" * 33}, {"firmware_version": "v\u00e9"}, {"firmware_version": "a\x00b"},
        {"wifi_connected": "true"}, {"wifi_connected": 1}, {"wifi_connected": None}, {"fpga_connected": "yes"},
        {"fpga_connected": True, "fpga_board": "RealDigital Boolean"},
        {"fpga_connected": True, "fpga_family": "Spartan-7", "fpga_part": "XC7S50"},
        {"running_fpga_version": ""}, {"fpga_part": "x" * 65},
    ],
)
def test_heartbeat_rejects_invalid_bodies(client, overrides):
    device_id, credential = register(client)
    body = {"device_id": device_id, "firmware_version": "1.0.0", "wifi_connected": True, "fpga_connected": False}
    body.update(overrides)
    response = client.post("/api/v1/devices/heartbeat", json=body, headers=device_auth(credential))
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_connected_without_identity_fields_is_accepted(client):
    device_id, credential = register(client)
    assert beat(client, device_id, credential, fpga_connected=True, running_fpga_version="1.0").status_code == 200


def test_unknown_fields_are_ignored_and_secrets_are_never_stored(client):
    device_id, credential = register(client)
    response = beat(client, device_id, credential, wifi_password="hunter2", ssid="HomeNet", extra={"a": 1})
    assert response.status_code == 200 and "hunter2" not in response.text
    stored = str(client.devices_repo.devices[device_id])
    assert "hunter2" not in stored and "HomeNet" not in stored


def test_duplicate_heartbeats_are_fine(client):
    device_id, credential = register(client)
    assert [beat(client, device_id, credential).status_code for _ in range(3)] == [200, 200, 200]


def test_errors_never_echo_the_credential(client):
    device_id, credential = register(client)
    response = beat(client, device_id, credential, firmware_version="")
    assert credential not in response.text


# ------------------------------------------------------------------ identify

def test_identify_success_shape_and_statuses(client):
    device_id, credential = register(client)
    response = client.post(f"/api/v1/devices/{device_id}/identify", headers=device_auth(credential),
                           json={**IDENT, "board_id": "BOOLEAN-01", "fpga_id": "0x1A2B", "hw_revision": "A", "design_version": "1.0"})
    body = response.json()
    assert response.status_code == 200 and set(body) == {"success", "device_id", "identity_status", "recorded_at"}
    assert body["identity_status"] == "matched" and body["device_id"] == device_id and Z.match(body["recorded_at"])
    partial = client.post(f"/api/v1/devices/{device_id}/identify", headers=device_auth(credential),
                          json={"fpga_family": "Spartan-7", "fpga_part": "XC7S50", "protocol_version": "1", "board_id": "B1"})
    assert partial.json()["identity_status"] == "partial"
    mismatch = client.post(f"/api/v1/devices/{device_id}/identify", headers=device_auth(credential),
                           json={**IDENT, "fpga_part": "XC7A35T"})
    assert mismatch.json()["identity_status"] == "mismatch"


@pytest.mark.parametrize(
    "payload",
    [
        {}, {"fpga_family": "Spartan-7", "fpga_part": "XC7S50", "protocol_version": "1"},
        {"fpga_board": "RealDigital Boolean", "fpga_part": "XC7S50", "protocol_version": "1"},
        {**IDENT, "protocol_version": None}, {**IDENT, "extra": 1}, {**IDENT, "wifi_password": "x"},
        {**IDENT, "fpga_id": "x" * 65}, {**IDENT, "fpga_part": "bad\x00"},
    ],
)
def test_identify_rejects_invalid_bodies(client, payload):
    device_id, credential = register(client)
    response = client.post(f"/api/v1/devices/{device_id}/identify", headers=device_auth(credential), json=payload)
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"


def test_identify_with_wrong_or_malformed_path_id_is_an_auth_failure_not_a_404(client):
    a_id, a_cred = register(client, "A")
    b_id, _ = register(client, "B")
    for path_id in [b_id, "DEV-000099", "nope", "DEV-1"]:
        response = client.post(f"/api/v1/devices/{path_id}/identify", headers=device_auth(a_cred), json=IDENT)
        assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_device_credential", path_id


def test_identify_requires_a_device_credential(client):
    device_id, _ = register(client)
    assert client.post(f"/api/v1/devices/{device_id}/identify", json=IDENT).status_code == 401
    assert client.post(f"/api/v1/devices/{device_id}/identify", json=IDENT, headers=user()).status_code == 401


# ------------------------------------------------------------------ user status endpoint

def test_status_endpoint_shape_and_lifecycle(client):
    device_id, credential = register(client)
    path = f"/api/v1/devices/{device_id}/status"
    body = client.get(path, headers=user()).json()
    assert set(body) == {
        "device_id", "status", "last_seen", "seconds_since_last_seen", "online_threshold_seconds", "firmware_version",
        "wifi_connected", "fpga_connected", "running_fpga_version", "identity_status", "reported_fpga", "pending_commands"}
    assert (body["status"], body["last_seen"], body["seconds_since_last_seen"]) == ("unknown", None, None)
    assert body["online_threshold_seconds"] == 90 and body["pending_commands"] == 0

    beat(client, device_id, credential, fpga_connected=True, fpga_board="RealDigital Boolean", fpga_family="Spartan-7",
         fpga_part="XC7S50", running_fpga_version="1.0")
    body = client.get(path, headers=user()).json()
    assert (body["status"], body["seconds_since_last_seen"], body["firmware_version"]) == ("online", 0, "1.0.0")
    assert (body["identity_status"], body["reported_fpga"]["source"]) == ("matched", "heartbeat")

    client.devices_repo.now += timedelta(seconds=91)
    body = client.get(path, headers=user()).json()
    assert (body["status"], body["seconds_since_last_seen"]) == ("offline", 91)


def test_status_endpoint_is_owner_only_and_user_authenticated(client):
    device_id, credential = register(client)
    path = f"/api/v1/devices/{device_id}/status"
    assert client.get(path).status_code == 401
    assert client.get(path, headers=device_auth(credential)).status_code == 401
    assert client.get(path, headers=user("bob")).status_code == 404
    client.devices_repo.open_commands[device_id] = 3
    assert client.get(path, headers=user()).json()["pending_commands"] == 3


def test_openapi_documents_device_auth_scheme(client):
    spec = client.get("/openapi.json").json()
    assert "DeviceCredential" in spec["components"]["securitySchemes"]
    assert "post" in spec["paths"]["/api/v1/devices/heartbeat"]
    assert "post" in spec["paths"]["/api/v1/devices/{device_id}/identify"]
    assert "get" in spec["paths"]["/api/v1/devices/{device_id}/status"]
