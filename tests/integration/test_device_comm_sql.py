"""SQL-level tests for authentication, heartbeat and identify against a real database
(Part 5). Never executed so far; see tests/integration/README.md."""

import asyncio
from uuid import UUID

import pytest
from sqlalchemy.exc import IntegrityError

from app.core.security import hash_device_credential
from app.repositories.commands import SqlCommandRepository
from app.repositories.device_comm import SqlDeviceCommRepository
from app.repositories.projects import SqlProjectRepository
from app.repositories.rows import HeartbeatIdentity
from tests.integration.helpers import admin_exec, device_state, new_device, new_project

comm = SqlDeviceCommRepository()


async def heartbeat(db, credential, **overrides):
    args = dict(firmware_version="1.0.0", wifi_connected=True, fpga_connected=False, running_fpga_version=None, identity=None)
    args.update(overrides)
    async with db.transaction() as conn:
        device = await comm.authenticate(conn, credential_hash=hash_device_credential(credential))
        assert device is not None
        return await comm.record_heartbeat(conn, device_id=device.id, **args)


async def test_authenticate_matches_only_the_exact_credential(db, make_user):
    owner = await make_user()
    pid = await new_project(db, owner)
    device_a, cred_a = await new_device(db, owner, pid, "A")
    device_b, cred_b = await new_device(db, owner, pid, "B")
    async with db.transaction() as conn:
        found = await comm.authenticate(conn, credential_hash=hash_device_credential(cred_a))
        other = await comm.authenticate(conn, credential_hash=hash_device_credential(cred_b))
        unknown = await comm.authenticate(conn, credential_hash=hash_device_credential(cred_a + "x"))
    assert found.public_id == device_a.public_id and other.public_id == device_b.public_id and unknown is None
    assert (found.declared_board, found.declared_family, found.declared_part) == ("RealDigital Boolean", "Spartan-7", "XC7S50")


async def test_devices_in_deleted_projects_cannot_authenticate(db, make_user):
    owner = await make_user()
    pid = await new_project(db, owner)
    _, credential = await new_device(db, owner, pid)
    async with db.transaction() as conn:
        assert await comm.authenticate(conn, credential_hash=hash_device_credential(credential)) is not None
        await SqlProjectRepository().soft_delete(conn, owner_id=owner, public_id=pid)
    async with db.transaction() as conn:
        assert await comm.authenticate(conn, credential_hash=hash_device_credential(credential)) is None


async def test_heartbeat_records_state_and_keeps_first_seen(db, admin, make_user):
    owner = await make_user()
    device, credential = await new_device(db, owner, await new_project(db, owner))
    first_seen_at, db_now = await heartbeat(db, credential, firmware_version="1.0.0")
    state = await device_state(admin, device.public_id)
    assert state["first_seen_at"] == state["last_seen_at"] == first_seen_at and db_now >= first_seen_at
    await asyncio.sleep(0.05)
    last_seen, _ = await heartbeat(db, credential, firmware_version="1.0.1", wifi_connected=False)
    state = await device_state(admin, device.public_id)
    assert last_seen > first_seen_at and state["last_seen_at"] == last_seen
    assert state["first_seen_at"] == first_seen_at  # set once
    assert (state["firmware_version"], state["wifi_connected"]) == ("1.0.1", False)


async def test_heartbeat_identity_source_and_timestamp_follow_coalesce_semantics(db, admin, make_user):
    owner = await make_user()
    device, credential = await new_device(db, owner, await new_project(db, owner))
    identity = HeartbeatIdentity(board="RealDigital Boolean", family="Spartan-7", part="XC7S50", status="matched")

    await heartbeat(db, credential, fpga_connected=True, running_fpga_version="1.0", identity=identity)
    state = await device_state(admin, device.public_id)
    assert (state["identity_source"], state["identity_status"], state["fpga_part"]) == ("heartbeat", "matched", "XC7S50")
    reported_at = state["identity_reported_at"]
    assert reported_at is not None

    await asyncio.sleep(0.05)
    await heartbeat(db, credential, fpga_connected=True, identity=identity)
    assert (await device_state(admin, device.public_id))["identity_reported_at"] == reported_at  # not reset by later heartbeats

    async with db.transaction() as conn:
        dev = await comm.authenticate(conn, credential_hash=hash_device_credential(credential))
        await comm.record_identity(conn, device_id=dev.id, board="RealDigital Boolean", family="Spartan-7", part="XC7S50",
                                   fpga_id="0x1A2B", board_id="BOOLEAN-01", hw_revision="A", design_version="1.0",
                                   protocol_version="1", identity_status="matched")
    await heartbeat(db, credential, fpga_connected=True, identity=identity)
    state = await device_state(admin, device.public_id)
    assert state["identity_source"] == "identify"  # a heartbeat never downgrades identify
    assert (state["fpga_id"], state["fpga_board_id"], state["fpga_hw_revision"], state["fpga_protocol_version"]) == ("0x1A2B", "BOOLEAN-01", "A", "1")


async def test_disconnected_heartbeat_clears_the_running_version(db, admin, make_user):
    owner = await make_user()
    device, credential = await new_device(db, owner, await new_project(db, owner))
    await heartbeat(db, credential, fpga_connected=True, running_fpga_version="1.0")
    await heartbeat(db, credential, fpga_connected=False, running_fpga_version=None)
    state = await device_state(admin, device.public_id)
    assert state["fpga_connected"] is False and state["running_fpga_version"] is None


async def test_identify_overwrites_everything_and_leaves_last_seen_alone(db, admin, make_user):
    owner = await make_user()
    device, credential = await new_device(db, owner, await new_project(db, owner))
    async with db.transaction() as conn:
        dev = await comm.authenticate(conn, credential_hash=hash_device_credential(credential))
        await comm.record_identity(conn, device_id=dev.id, board=None, family="Spartan-7", part="XC7A35T", fpga_id="1", board_id="B",
                                   hw_revision="A", design_version="1", protocol_version="1", identity_status="mismatch")
        await comm.record_identity(conn, device_id=dev.id, board="RealDigital Boolean", family="Spartan-7", part="XC7S50", fpga_id=None,
                                   board_id=None, hw_revision=None, design_version=None, protocol_version="2", identity_status="matched")
    state = await device_state(admin, device.public_id)
    assert (state["fpga_part"], state["fpga_id"], state["fpga_board_id"], state["fpga_protocol_version"], state["identity_status"]) == (
        "XC7S50", None, None, "2", "matched")
    assert state["last_seen_at"] is None and state["identity_source"] == "identify"


async def test_database_constraints_back_up_the_request_validation(db, make_user):
    owner = await make_user()
    _, credential = await new_device(db, owner, await new_project(db, owner))
    with pytest.raises(IntegrityError):
        await heartbeat(db, credential, firmware_version="x" * 33)
    with pytest.raises(IntegrityError):
        await heartbeat(db, credential, firmware_version="")
    with pytest.raises(IntegrityError):
        await heartbeat(db, credential, identity=HeartbeatIdentity("b", "f", "p", status="bogus"))


async def test_concurrent_heartbeats_all_succeed_without_deadlock(db, admin, make_user):
    owner = await make_user()
    device, credential = await new_device(db, owner, await new_project(db, owner))
    identity = HeartbeatIdentity(board="RealDigital Boolean", family="Spartan-7", part="XC7S50", status="matched")
    results = await asyncio.wait_for(
        asyncio.gather(*[heartbeat(db, credential, fpga_connected=True, identity=identity) for _ in range(8)]), timeout=30)
    assert len(results) == 8
    state = await device_state(admin, device.public_id)
    assert state["identity_status"] == "matched" and state["identity_source"] == "heartbeat"


async def test_the_device_row_lock_serialises_device_requests_but_does_not_block_command_inserts(db, make_user):
    owner = await make_user()
    device, credential = await new_device(db, owner, await new_project(db, owner))
    credential_hash = hash_device_credential(credential)
    commands = SqlCommandRepository()

    async def second_authentication():
        async with db.transaction() as conn:
            return await comm.authenticate(conn, credential_hash=credential_hash)

    async with db.transaction() as holder:
        assert await comm.authenticate(holder, credential_hash=credential_hash) is not None  # takes the row lock

        # 1) Enqueueing a command (foreign-key check on the device) must NOT wait for the lock.
        async def enqueue():
            async with db.transaction() as conn:
                return await commands.enqueue(conn, device_public_id=device.public_id, command_type="request_identify",
                                              payload={}, max_attempts=3)
        assert await asyncio.wait_for(enqueue(), timeout=5) is not None

        # 2) A second device request for the same device waits until the holder commits.
        waiter = asyncio.ensure_future(second_authentication())
        done, _ = await asyncio.wait({waiter}, timeout=0.7)
        assert not done, "the second request should be blocked by the row lock"
    assert (await asyncio.wait_for(waiter, timeout=5)).public_id == device.public_id
