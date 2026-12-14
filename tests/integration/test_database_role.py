"""Proves the restricted role is actually restricted (migration 001_init.sql)."""

import uuid

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError


async def test_startup_checks_pass_for_the_restricted_role(db):
    await db.startup_checks()


async def test_role_has_no_elevated_attributes(db):
    async with db.transaction() as conn:
        row = (await conn.execute(text(
            "SELECT rolsuper, rolbypassrls, rolcreaterole, rolcreatedb, rolreplication "
            "FROM pg_roles WHERE rolname = current_user"))).one()
    assert not any(row)


@pytest.mark.parametrize(
    "statement",
    [
        "DELETE FROM fpga_cloud.projects",
        "DELETE FROM fpga_cloud.devices",
        "DELETE FROM fpga_cloud.device_commands",
        "UPDATE fpga_cloud.projects SET owner_id = gen_random_uuid()",
        "UPDATE fpga_cloud.projects SET public_id = 'PRJ-999999'",
        "UPDATE fpga_cloud.devices SET credential_hash = repeat('a', 64)",
        "UPDATE fpga_cloud.devices SET project_id = gen_random_uuid()",
        "UPDATE fpga_cloud.devices SET declared_fpga_part = 'X'",
        "CREATE TABLE fpga_cloud.evil (id int)",
        "TRUNCATE fpga_cloud.projects",
    ],
)
async def test_forbidden_statements_are_denied(db, statement):
    with pytest.raises(DBAPIError) as excinfo:
        async with db.transaction() as conn:
            await conn.execute(text(statement))
    assert "permission denied" in str(excinfo.value).lower() or "must be owner" in str(excinfo.value).lower()


async def test_app_role_cannot_set_the_public_id_on_insert(db, make_user):
    owner = await make_user()
    with pytest.raises(DBAPIError):
        async with db.transaction() as conn:
            await conn.execute(
                text("INSERT INTO fpga_cloud.projects (public_id, owner_id, name) VALUES ('PRJ-000001', :o, 'x')"),
                {"o": uuid.UUID(owner)},
            )
