"""HTTP-level tests for commands/next and ack (FastAPI TestClient, in-memory fakes). Not SQL tests."""

import asyncio
import re

import pytest
from fastapi.testclient import TestClient

from app.api.v1.device_comm import get_command_service, get_device_comm_service
from app.api.v1.devices import get_device_service
from app.api.v1.projects import get_project_service
from app.main import create_app
from app.services.commands import CommandService
from app.services.device_comm import DeviceCommService
from app.services.devices import DeviceService
from app.services.projects import ProjectService
from tests.fakes import (
    FakeDb, FakeVerifier, InMemoryCommandRepository, InMemoryDeviceCommRepository, InMemoryDeviceRepository,
    InMemoryProjectRepository,
)

Z = re.compile(r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ$")
UNKNOWN_COMMAND = "30000000-0000-4000-8000-000000000001"


@pytest.fixture
def client(make_settings):
    db = FakeDb()
    projects = InMemoryProjectRepository()
    devices = InMemoryDeviceRepository(projects)
    comm = InMemoryDeviceCommRepository(devices)
    commands = InMemoryCommandRepository(devices)
    service = CommandService(db, comm, commands, lease_seconds=60, max_attempts=3, retry_backoff_seconds=15)
    app = create_app(make_settings(), db=db, jwt_verifier=FakeVerifier(), run_startup_checks=False)
    app.dependency_overrides[get_project_service] = lambda: ProjectService(db, projects)
    app.dependency_overrides[get_device_service] = lambda: DeviceService(db, devices)
    app.dependency_overrides[get_device_comm_service] = lambda: DeviceCommService(db, comm)
    app.dependency_overrides[get_command_service] = lambda: service
    c = TestClient(app, raise_server_exceptions=False)
    c.service, c.commands_repo, c.devices_repo = service, commands, devices
    return c


def user(who="alice"):
    return {"Authorization": f"Bearer {who}"}


def dev(credential):
    return {"Authorization": f"Device {credential}"}


def register(client, name="Bench"):
    items = client.get("/api/v1/projects", headers=user()).json()["items"]
    pid = items[0]["project_id"] if items else client.post("/api/v1/projects", json={"name": "lab"}, headers=user()).json()["project_id"]
    body = client.post(f"/api/v1/projects/{pid}/devices", headers=user(),
                       json={"name": name, "esp32_model": "ESP32", "fpga_board": "RealDigital Boolean"}).json()
    return body["device"]["device_id"], body["credential"]["value"]


def enqueue(client, device_id):
    return asyncio.run(client.service.enqueue(device_public_id=device_id, command_type="request_identify"))


def poll(client, device_id, credential):
    return client.get(f"/api/v1/devices/{device_id}/commands/next", headers=dev(credential))


def ack(client, device_id, credential, command_id, **body):
    payload = {"attempt": 1, "outcome": "succeeded"}
    payload.update(body)
    return client.post(f"/api/v1/devices/{device_id}/commands/{command_id}/ack", json=payload, headers=dev(credential))


# ------------------------------------------------------------------ commands/next

def test_empty_queue_is_200_with_null_command(client):
    device_id, credential = register(client)
    response = poll(client, device_id, credential)
    assert response.status_code == 200 and response.json() == {"command": None}


def test_poll_returns_the_documented_command_shape_and_leases_it(client):
    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    response = poll(client, device_id, credential)
    body = response.json()
    assert response.status_code == 200 and set(body) == {"command"}
    command = body["command"]
    assert set(command) == {"id", "type", "payload", "attempt", "max_attempts", "lease_expires_at", "created_at"}
    assert command["id"] == command_id and command["type"] == "request_identify" and command["payload"] == {}
    assert (command["attempt"], command["max_attempts"]) == (1, 3)
    assert Z.match(command["lease_expires_at"]) and Z.match(command["created_at"])
    assert poll(client, device_id, credential).json() == {"command": None}  # leased: not handed out twice


def test_poll_requires_a_valid_device_credential(client):
    a_id, a_cred = register(client, "A")
    b_id, _ = register(client, "B")
    enqueue(client, a_id)
    attempts = [({}, a_id), ({"Authorization": f"Bearer alice"}, a_id), (dev("dc_" + "A" * 43), a_id),
                (dev(a_cred), b_id), (dev(a_cred), "DEV-000099"), (dev(a_cred), "nope")]
    errors = []
    for headers, path_id in attempts:
        response = client.get(f"/api/v1/devices/{path_id}/commands/next", headers=headers)
        assert response.status_code == 401 and response.json()["error"]["code"] == "invalid_device_credential", (headers, path_id)
        errors.append(response.json()["error"])
    assert all(e == errors[0] for e in errors)
    assert next(iter(client.commands_repo.commands.values()))["attempts"] == 0  # nothing was leased


def test_only_one_command_is_in_flight_per_device(client):
    device_id, credential = register(client)
    first, second = enqueue(client, device_id), enqueue(client, device_id)
    assert poll(client, device_id, credential).json()["command"]["id"] == first
    assert poll(client, device_id, credential).json() == {"command": None}  # first is still leased
    assert ack(client, device_id, credential, first).status_code == 200
    assert poll(client, device_id, credential).json()["command"]["id"] == second


def test_poll_is_get_only(client):
    device_id, credential = register(client)
    assert client.post(f"/api/v1/devices/{device_id}/commands/next", headers=dev(credential), json={}).status_code in (404, 405)


# ------------------------------------------------------------------ ack

def test_ack_success_shape_and_idempotent_repeat(client):
    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    poll(client, device_id, credential)
    first = ack(client, device_id, credential, command_id, result={"fpga": "ok"})
    assert first.status_code == 200
    assert first.json() == {"success": True, "command_id": command_id, "status": "succeeded", "attempts": 1}
    assert ack(client, device_id, credential, command_id).json() == first.json()


def test_conflicting_and_stale_acks_are_409(client):
    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    poll(client, device_id, credential)
    assert ack(client, device_id, credential, command_id, attempt=2).status_code == 409  # not the leased attempt
    assert ack(client, device_id, credential, command_id).status_code == 200
    conflict = ack(client, device_id, credential, command_id, outcome="failed")
    assert conflict.status_code == 409 and conflict.json()["error"]["code"] == "command_state_conflict"


def test_retryable_failure_reports_pending_then_the_command_returns(client):
    from datetime import timedelta

    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    poll(client, device_id, credential)
    response = ack(client, device_id, credential, command_id, outcome="failed", retryable=True, error_message="uart timeout")
    assert response.json()["status"] == "pending" and response.json()["attempts"] == 1
    assert poll(client, device_id, credential).json() == {"command": None}  # backing off
    client.devices_repo.now += timedelta(seconds=15)
    again = poll(client, device_id, credential).json()["command"]
    assert again["id"] == command_id and again["attempt"] == 2


def test_non_retryable_failure_is_final(client):
    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    poll(client, device_id, credential)
    assert ack(client, device_id, credential, command_id, outcome="failed", error_message="no fpga").json()["status"] == "failed"


def test_unknown_foreign_and_malformed_command_ids_are_404(client):
    a_id, a_cred = register(client, "A")
    b_id, b_cred = register(client, "B")
    command_id = enqueue(client, a_id)
    poll(client, a_id, a_cred)
    for cid in [UNKNOWN_COMMAND, "not-a-uuid", "123"]:
        response = ack(client, a_id, a_cred, cid)
        assert response.status_code == 404 and response.json()["error"]["code"] == "command_not_found", cid
    assert ack(client, b_id, b_cred, command_id).status_code == 404  # B cannot touch A's command


def test_ack_requires_a_valid_device_credential(client):
    a_id, a_cred = register(client, "A")
    b_id, b_cred = register(client, "B")
    command_id = enqueue(client, a_id)
    poll(client, a_id, a_cred)
    for headers, path_id in [({}, a_id), ({"Authorization": "Bearer alice"}, a_id), (dev(b_cred), a_id), (dev(a_cred), b_id)]:
        response = client.post(f"/api/v1/devices/{path_id}/commands/{command_id}/ack", json={"attempt": 1, "outcome": "succeeded"}, headers=headers)
        assert response.status_code == 401, (headers, path_id)


@pytest.mark.parametrize(
    "payload",
    [
        {}, {"attempt": 1}, {"outcome": "succeeded"}, {"attempt": 0, "outcome": "succeeded"},
        {"attempt": 11, "outcome": "succeeded"}, {"attempt": "1", "outcome": "succeeded"}, {"attempt": 1.5, "outcome": "succeeded"},
        {"attempt": 1, "outcome": "done"}, {"attempt": 1, "outcome": "succeeded", "extra": 1},
        {"attempt": 1, "outcome": "succeeded", "result": [1, 2]}, {"attempt": 1, "outcome": "succeeded", "result": "x"},
        {"attempt": 1, "outcome": "succeeded", "result": {"a": "x" * 5000}},
        {"attempt": 1, "outcome": "succeeded", "result": {"a": "nul\x00"}},
        {"attempt": 1, "outcome": "failed", "error_message": "x" * 501},
        {"attempt": 1, "outcome": "failed", "error_message": "bad\x00"},
        {"attempt": 1, "outcome": "failed", "retryable": "yes"},
    ],
)
def test_ack_rejects_invalid_bodies(client, payload):
    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    poll(client, device_id, credential)
    response = client.post(f"/api/v1/devices/{device_id}/commands/{command_id}/ack", json=payload, headers=dev(credential))
    assert response.status_code == 422 and response.json()["error"]["code"] == "validation_error"
    assert response.json()["error"]["details"]


def test_validation_errors_do_not_echo_submitted_values(client):
    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    poll(client, device_id, credential)
    response = ack(client, device_id, credential, command_id, error_message="SECRET" * 100)
    assert "SECRET" not in response.text and credential not in response.text


# ------------------------------------------------------------------ user view and docs

def test_user_status_counts_open_commands(client):
    device_id, credential = register(client)
    command_id = enqueue(client, device_id)
    path = f"/api/v1/devices/{device_id}/status"
    assert client.get(path, headers=user()).json()["pending_commands"] == 1
    poll(client, device_id, credential)
    assert client.get(path, headers=user()).json()["pending_commands"] == 1
    ack(client, device_id, credential, command_id)
    assert client.get(path, headers=user()).json()["pending_commands"] == 0


def test_openapi_documents_command_endpoints(client):
    spec = client.get("/openapi.json").json()
    assert "get" in spec["paths"]["/api/v1/devices/{device_id}/commands/next"]
    ack_op = spec["paths"]["/api/v1/devices/{device_id}/commands/{command_id}/ack"]["post"]
    assert {"200", "401", "404", "409", "422"} <= set(ack_op["responses"])
