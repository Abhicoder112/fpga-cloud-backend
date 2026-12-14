"""Service-level device tests with in-memory fakes (no database, no HTTP)."""

import re

from app.core.security import hash_device_credential
from app.errors import DeviceNotFoundError, ProjectNotFoundError, ValidationFailedError
from app.services.devices import DeviceService
from app.services.projects import ProjectService
from tests.fakes import ALICE, BOB, FakeDb, InMemoryDeviceRepository, InMemoryProjectRepository


def make():
    db = FakeDb()
    projects = InMemoryProjectRepository()
    devices = InMemoryDeviceRepository(projects)
    return DeviceService(db, devices), ProjectService(db, projects), devices, projects, db


async def project(project_service, owner=ALICE, name="lab"):
    return (await project_service.create(owner_id=owner, name=name, description=None)).public_id


async def register(service, pid, owner=ALICE, **overrides):
    args = dict(owner_id=owner, project_public_id=pid, name="Bench 1", description=None,
                esp32_model="ESP32", fpga_board="RealDigital Boolean", fpga_family=None, fpga_part=None)
    args.update(overrides)
    return await service.register(**args)


async def expect(coro, exc_type):
    try:
        await coro
    except exc_type as exc:
        return exc
    raise AssertionError(f"expected {exc_type.__name__}")


async def test_register_returns_device_and_one_time_credential():
    service, projects, _, _, _ = make()
    pid = await project(projects)
    result = await register(service, pid)
    assert re.fullmatch(r"dc_[A-Za-z0-9_-]{43}", result.credential)
    device = result.device
    assert (device.public_id, device.project_public_id) == ("DEV-000001", pid)
    assert (device.declared_fpga_board, device.declared_fpga_family, device.declared_fpga_part) == (
        "RealDigital Boolean", "Spartan-7", "XC7S50")
    assert device.last_seen_at is None and device.identity_status == "unreported"
    assert result.credential_issued_at is not None


async def test_only_the_hash_is_stored_never_the_raw_credential():
    service, projects, fake_devices, _, _ = make()
    pid = await project(projects)
    result = await register(service, pid)
    stored = fake_devices.devices["DEV-000001"]
    assert stored["credential_hash"] == hash_device_credential(result.credential)
    assert result.credential not in [str(v) for v in stored.values()]


async def test_every_device_gets_its_own_credential():
    service, projects, _, _, _ = make()
    pid = await project(projects)
    first, second = await register(service, pid), await register(service, pid, name="Bench 2")
    assert first.credential != second.credential
    assert hash_device_credential(first.credential) != hash_device_credential(second.credential)
    assert (first.device.public_id, second.device.public_id) == ("DEV-000001", "DEV-000002")


async def test_invalid_hardware_is_a_422_with_field_locations_and_touches_no_database():
    service, projects, _, _, db = make()
    pid = await project(projects)
    before = db.committed
    exc = await expect(register(service, pid, fpga_part="XC7A35T"), ValidationFailedError)
    assert exc.status_code == 422 and exc.code == "validation_error"
    assert exc.details == [{"loc": ["body", "fpga_part"], "msg": exc.details[0]["msg"], "type": "value_error"}]
    assert db.committed == before


async def test_hardware_errors_do_not_echo_input():
    service, projects, _, _, _ = make()
    pid = await project(projects)
    exc = await expect(register(service, pid, esp32_model="EVIL<script>", fpga_board="EVIL-BOARD"), ValidationFailedError)
    assert {d["loc"][1] for d in exc.details} == {"esp32_model", "fpga_board"}
    assert "EVIL" not in str(exc.details)


async def test_cannot_register_into_someone_elses_or_a_missing_or_a_deleted_project():
    service, projects, _, _, _ = make()
    pid = await project(projects)
    await expect(register(service, pid, owner=BOB), ProjectNotFoundError)
    await expect(register(service, "PRJ-000099"), ProjectNotFoundError)
    await projects.delete(owner_id=ALICE, public_id=pid)
    await expect(register(service, pid), ProjectNotFoundError)


async def test_registration_updates_the_projects_device_count():
    service, projects, _, _, _ = make()
    pid = await project(projects)
    await register(service, pid)
    await register(service, pid, name="Bench 2")
    assert (await projects.get(owner_id=ALICE, public_id=pid)).device_count == 2


async def test_list_for_project_distinguishes_empty_from_missing():
    service, projects, _, _, _ = make()
    pid = await project(projects)
    assert await service.list_for_project(owner_id=ALICE, project_public_id=pid, limit=25, offset=0) == ([], 0)
    await expect(service.list_for_project(owner_id=BOB, project_public_id=pid, limit=25, offset=0), ProjectNotFoundError)
    await expect(service.list_for_project(owner_id=ALICE, project_public_id="PRJ-000099", limit=25, offset=0), ProjectNotFoundError)


async def test_lists_are_newest_first_paginated_and_scoped():
    service, projects, _, _, _ = make()
    first, second = await project(projects, name="one"), await project(projects, name="two")
    for i in range(3):
        await register(service, first, name=f"a{i}")
    await register(service, second, name="b0")
    rows, total = await service.list_for_project(owner_id=ALICE, project_public_id=first, limit=2, offset=0)
    assert [r.name for r in rows] == ["a2", "a1"] and total == 3
    everything, total_all = await service.list_all(owner_id=ALICE, limit=25, offset=0)
    assert [r.name for r in everything] == ["b0", "a2", "a1", "a0"] and total_all == 4
    assert await service.list_all(owner_id=BOB, limit=25, offset=0) == ([], 0)


async def test_get_is_owner_only_and_hidden_after_project_soft_delete():
    service, projects, _, _, _ = make()
    pid = await project(projects)
    device_id = (await register(service, pid)).device.public_id
    assert (await service.get(owner_id=ALICE, device_public_id=device_id)).name == "Bench 1"
    await expect(service.get(owner_id=BOB, device_public_id=device_id), DeviceNotFoundError)
    await expect(service.get(owner_id=ALICE, device_public_id="DEV-000099"), DeviceNotFoundError)
    await projects.delete(owner_id=ALICE, public_id=pid)
    await expect(service.get(owner_id=ALICE, device_public_id=device_id), DeviceNotFoundError)
    assert await service.list_all(owner_id=ALICE, limit=25, offset=0) == ([], 0)
