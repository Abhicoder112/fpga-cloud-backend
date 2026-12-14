"""Shared helpers for the integration tests."""

from sqlalchemy import text

from app.core.security import generate_device_credential, hash_device_credential
from app.repositories.devices import SqlDeviceRepository
from app.repositories.projects import SqlProjectRepository

projects = SqlProjectRepository()
devices = SqlDeviceRepository()


async def new_project(db, owner, name="lab"):
    async with db.transaction() as conn:
        return (await projects.create(conn, owner_id=owner, name=name, description=None)).public_id


async def new_device(db, owner, project_public_id, name="Bench 1"):
    """Returns (DeviceRow, raw_credential)."""
    credential = generate_device_credential()
    async with db.transaction() as conn:
        created = await devices.create(
            conn, owner_id=owner, project_public_id=project_public_id, name=name, description=None,
            esp32_model="ESP32", declared_board="RealDigital Boolean", declared_family="Spartan-7",
            declared_part="XC7S50", credential_hash=hash_device_credential(credential),
        )
    assert created is not None, "project not found for this owner"
    return created[0], credential


async def device_state(admin, device_public_id):
    async with admin.begin() as conn:
        row = (await conn.execute(
            text("SELECT * FROM fpga_cloud.devices WHERE public_id = :p"), {"p": device_public_id})).mappings().one()
    return dict(row)


async def command_state(admin, command_id):
    from uuid import UUID

    async with admin.begin() as conn:
        row = (await conn.execute(
            text("SELECT * FROM fpga_cloud.device_commands WHERE id = :i"), {"i": UUID(command_id)})).mappings().one()
    return dict(row)


async def admin_exec(admin, sql, **params):
    async with admin.begin() as conn:
        await conn.execute(text(sql), params)
