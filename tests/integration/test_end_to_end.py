"""Service + real SQL end to end (no HTTP): register -> heartbeat -> identify -> enqueue -> poll -> ack.
Never executed so far; see tests/integration/README.md."""

from uuid import UUID

import pytest

from app.errors import CommandStateConflictError, InvalidDeviceCredentialError, ProjectNotFoundError
from app.repositories.commands import SqlCommandRepository
from app.repositories.device_comm import SqlDeviceCommRepository
from app.repositories.devices import SqlDeviceRepository
from app.repositories.projects import SqlProjectRepository
from app.core.security import hash_device_credential
from app.services.commands import CommandService
from app.services.device_comm import DeviceCommService, HeartbeatData, IdentifyData
from app.services.devices import DeviceService
from app.services.projects import ProjectService
from tests.integration.helpers import admin_exec, command_state


def build(db):
    return (
        ProjectService(db, SqlProjectRepository()),
        DeviceService(db, SqlDeviceRepository()),
        DeviceCommService(db, SqlDeviceCommRepository()),
        CommandService(db, SqlDeviceCommRepository(), SqlCommandRepository(),
                       lease_seconds=60, max_attempts=3, retry_backoff_seconds=15),
    )


async def test_full_device_lifecycle(db, admin, make_user):
    owner = await make_user()
    projects, devices, comm, commands = build(db)

    project = await projects.create(owner_id=owner, name="e2e", description=None)
    registered = await devices.register(
        owner_id=owner, project_public_id=project.public_id, name="Bench", description=None, esp32_model="ESP32",
        fpga_board="RealDigital Boolean", fpga_family=None, fpga_part=None)
    device_id, credential_hash = registered.device.public_id, hash_device_credential(registered.credential)

    # never seen yet
    row, pending = await devices.get_status(owner_id=owner, device_public_id=device_id)
    assert row.last_seen_at is None and pending == 0

    # heartbeat + identify
    beat = await comm.heartbeat(credential_hash=credential_hash, data=HeartbeatData(
        device_id=device_id, firmware_version="1.0.0", wifi_connected=True, fpga_connected=True,
        running_fpga_version="1.0", fpga_board="RealDigital Boolean", fpga_family="Spartan-7", fpga_part="XC7S50"))
    assert beat.status == "online"
    ident = await comm.identify(credential_hash=credential_hash, device_public_id=device_id, data=IdentifyData(
        board="RealDigital Boolean", family="Spartan-7", part="XC7S50", protocol_version="1", board_id="BOOLEAN-01"))
    assert ident.identity_status == "matched"

    # command round trip
    command_id = await commands.enqueue(device_public_id=device_id, command_type="request_identify")
    assert (await devices.get_status(owner_id=owner, device_public_id=device_id))[1] == 1
    command = await commands.next_command(credential_hash=credential_hash, device_public_id=device_id)
    assert (command.id, command.attempts) == (command_id, 1)
    assert await commands.next_command(credential_hash=credential_hash, device_public_id=device_id) is None

    ack = await commands.acknowledge(credential_hash=credential_hash, device_public_id=device_id, command_id=command_id,
                                     attempt=1, outcome="succeeded", result={"identified": True}, error_message=None, retryable=False)
    assert (ack.status, ack.attempts) == ("succeeded", 1)
    assert (await commands.acknowledge(credential_hash=credential_hash, device_public_id=device_id, command_id=command_id,
                                       attempt=1, outcome="succeeded", result=None, error_message=None, retryable=False)).status == "succeeded"
    with pytest.raises(CommandStateConflictError):
        await commands.acknowledge(credential_hash=credential_hash, device_public_id=device_id, command_id=command_id,
                                   attempt=1, outcome="failed", result=None, error_message=None, retryable=False)
    assert (await devices.get_status(owner_id=owner, device_public_id=device_id))[1] == 0
    assert (await command_state(admin, command_id))["status"] == "succeeded"


async def test_one_command_in_flight_end_to_end(db, make_user):
    owner = await make_user()
    projects, devices, _, commands = build(db)
    project = await projects.create(owner_id=owner, name="inflight", description=None)
    registered = await devices.register(owner_id=owner, project_public_id=project.public_id, name="B", description=None,
                                        esp32_model="ESP32", fpga_board="RealDigital Boolean", fpga_family=None, fpga_part=None)
    device_id, credential_hash = registered.device.public_id, hash_device_credential(registered.credential)
    first = await commands.enqueue(device_public_id=device_id, command_type="request_identify")
    second = await commands.enqueue(device_public_id=device_id, command_type="request_identify")

    got = await commands.next_command(credential_hash=credential_hash, device_public_id=device_id)
    assert got.id == first
    assert await commands.next_command(credential_hash=credential_hash, device_public_id=device_id) is None
    await commands.acknowledge(credential_hash=credential_hash, device_public_id=device_id, command_id=first, attempt=1,
                               outcome="succeeded", result=None, error_message=None, retryable=False)
    assert (await commands.next_command(credential_hash=credential_hash, device_public_id=device_id)).id == second


async def test_soft_deleting_the_project_locks_the_device_out_everywhere(db, make_user):
    owner = await make_user()
    projects, devices, comm, commands = build(db)
    project = await projects.create(owner_id=owner, name="gone", description=None)
    registered = await devices.register(owner_id=owner, project_public_id=project.public_id, name="B", description=None,
                                        esp32_model="ESP32", fpga_board="RealDigital Boolean", fpga_family=None, fpga_part=None)
    device_id, credential_hash = registered.device.public_id, hash_device_credential(registered.credential)
    await commands.enqueue(device_public_id=device_id, command_type="request_identify")
    await projects.delete(owner_id=owner, public_id=project.public_id)

    with pytest.raises(InvalidDeviceCredentialError):
        await comm.heartbeat(credential_hash=credential_hash, data=HeartbeatData(
            device_id=device_id, firmware_version="1", wifi_connected=True, fpga_connected=False))
    with pytest.raises(InvalidDeviceCredentialError):
        await commands.next_command(credential_hash=credential_hash, device_public_id=device_id)
    with pytest.raises(ProjectNotFoundError):
        await devices.register(owner_id=owner, project_public_id=project.public_id, name="C", description=None,
                               esp32_model="ESP32", fpga_board="RealDigital Boolean", fpga_family=None, fpga_part=None)


async def test_lease_expiry_redelivers_and_exhaustion_fails_through_the_service(db, admin, make_user):
    owner = await make_user()
    projects, devices, _, commands = build(db)
    project = await projects.create(owner_id=owner, name="lease", description=None)
    registered = await devices.register(owner_id=owner, project_public_id=project.public_id, name="B", description=None,
                                        esp32_model="ESP32", fpga_board="RealDigital Boolean", fpga_family=None, fpga_part=None)
    device_id, credential_hash = registered.device.public_id, hash_device_credential(registered.credential)
    command_id = await commands.enqueue(device_public_id=device_id, command_type="request_identify")

    for attempt in (1, 2, 3):
        got = await commands.next_command(credential_hash=credential_hash, device_public_id=device_id)
        assert (got.id, got.attempts) == (command_id, attempt)  # the unacknowledged command keeps coming back
        await admin_exec(admin, "UPDATE fpga_cloud.device_commands SET lease_expires_at = now() - interval '1 second' WHERE id = :i", i=UUID(command_id))
    assert await commands.next_command(credential_hash=credential_hash, device_public_id=device_id) is None
    state = await command_state(admin, command_id)
    assert (state["status"], state["attempts"], state["last_error"]) == ("failed", 3, "lease expired; max attempts exceeded")
