"""SQL-level tests for SqlDeviceRepository against a real database (never executed so far)."""

import re

import pytest
from sqlalchemy import text
from sqlalchemy.exc import IntegrityError

from app.core.device_status import compute_status
from app.core.security import generate_device_credential, hash_device_credential
from app.repositories.devices import SqlDeviceRepository
from app.repositories.projects import SqlProjectRepository

devices = SqlDeviceRepository()
projects = SqlProjectRepository()


async def new_project(db, owner, name="lab"):
    async with db.transaction() as conn:
        return (await projects.create(conn, owner_id=owner, name=name, description=None)).public_id


async def new_device(db, owner, project_public_id, name="Bench 1", credential=None):
    credential = credential or generate_device_credential()
    async with db.transaction() as conn:
        created = await devices.create(
            conn, owner_id=owner, project_public_id=project_public_id, name=name, description=None,
            esp32_model="ESP32", declared_board="RealDigital Boolean", declared_family="Spartan-7",
            declared_part="XC7S50", credential_hash=hash_device_credential(credential),
        )
    return created, credential


async def test_create_returns_the_device_and_stores_only_the_hash(db, admin, make_user):
    owner = await make_user()
    pid = await new_project(db, owner)
    (device, issued_at), credential = await new_device(db, owner, pid)
    assert re.fullmatch(r"DEV-\d{6,12}", device.public_id) and device.project_public_id == pid
    assert device.last_seen_at is None and device.identity_status == "unreported" and issued_at is not None
    async with admin.begin() as conn:
        row_text = (await conn.execute(
            text("SELECT to_jsonb(d)::text FROM fpga_cloud.devices d WHERE public_id = :p"), {"p": device.public_id}
        )).scalar_one()
        stored_hash = (await conn.execute(
            text("SELECT credential_hash FROM fpga_cloud.devices WHERE public_id = :p"), {"p": device.public_id}
        )).scalar_one()
    assert stored_hash == hash_device_credential(credential)
    assert credential not in row_text


async def test_cannot_create_in_foreign_missing_or_deleted_projects(db, make_user):
    alice, bob = await make_user(), await make_user()
    pid = await new_project(db, alice)
    assert (await new_device(db, bob, pid))[0] is None
    assert (await new_device(db, alice, "PRJ-999999"))[0] is None
    async with db.transaction() as conn:
        await projects.soft_delete(conn, owner_id=alice, public_id=pid)
    assert (await new_device(db, alice, pid))[0] is None


async def test_reads_are_owner_scoped_and_hidden_after_project_soft_delete(db, make_user):
    alice, bob = await make_user(), await make_user()
    pid = await new_project(db, alice)
    (device, _), _ = await new_device(db, alice, pid)
    async with db.transaction() as conn:
        assert (await devices.get(conn, owner_id=alice, device_public_id=device.public_id)) is not None
        assert (await devices.get(conn, owner_id=bob, device_public_id=device.public_id)) is None
        assert await devices.list_for_owner(conn, owner_id=bob, limit=25, offset=0) == ([], 0)
        assert await devices.project_exists(conn, owner_id=bob, project_public_id=pid) is False
        await projects.soft_delete(conn, owner_id=alice, public_id=pid)
    async with db.transaction() as conn:
        assert (await devices.get(conn, owner_id=alice, device_public_id=device.public_id)) is None
        assert await devices.list_for_owner(conn, owner_id=alice, limit=25, offset=0) == ([], 0)
        assert await devices.project_exists(conn, owner_id=alice, project_public_id=pid) is False


async def test_lists_total_order_and_project_filter(db, make_user):
    owner = await make_user()
    first, second = await new_project(db, owner, "one"), await new_project(db, owner, "two")
    for i in range(3):
        await new_device(db, owner, first, name=f"a{i}")
    await new_device(db, owner, second, name="b0")
    async with db.transaction() as conn:
        rows, total = await devices.list_for_owner(conn, owner_id=owner, limit=2, offset=0, project_public_id=first)
        everything, total_all = await devices.list_for_owner(conn, owner_id=owner, limit=25, offset=0)
        beyond, total_beyond = await devices.list_for_owner(conn, owner_id=owner, limit=2, offset=50)
        counted = await projects.get(conn, owner_id=owner, public_id=first)
    assert [r.name for r in rows] == ["a2", "a1"] and total == 3
    assert [r.name for r in everything] == ["b0", "a2", "a1", "a0"] and total_all == 4
    assert beyond == [] and total_beyond == 4
    assert counted.device_count == 3


async def test_status_is_computed_against_the_database_clock(db, admin, make_user):
    owner = await make_user()
    pid = await new_project(db, owner)
    (device, _), _ = await new_device(db, owner, pid)
    for interval, expected in [(None, "unknown"), ("30 seconds", "online"), ("89 seconds", "online"), ("200 seconds", "offline")]:
        async with admin.begin() as conn:
            await conn.execute(
                text("UPDATE fpga_cloud.devices SET last_seen_at = "
                     + ("NULL" if interval is None else f"now() - interval '{interval}'") + " WHERE public_id = :p"),
                {"p": device.public_id},
            )
        async with db.transaction() as conn:
            row = await devices.get(conn, owner_id=owner, device_public_id=device.public_id)
        assert compute_status(row.last_seen_at, row.db_now) == expected, interval


async def test_credential_hashes_are_unique_and_checked(db, make_user):
    owner = await make_user()
    pid = await new_project(db, owner)
    credential = generate_device_credential()
    await new_device(db, owner, pid, credential=credential)
    with pytest.raises(IntegrityError):
        await new_device(db, owner, pid, name="clone", credential=credential)
    with pytest.raises(IntegrityError):
        async with db.transaction() as conn:
            await devices.create(
                conn, owner_id=owner, project_public_id=pid, name="bad", description=None, esp32_model="ESP32",
                declared_board="b", declared_family="f", declared_part="p", credential_hash="not-a-sha256",
            )
