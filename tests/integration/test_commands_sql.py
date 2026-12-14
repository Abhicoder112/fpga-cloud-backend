"""SQL-level tests for the command queue against a real database (Part 6). Never executed so far;
see tests/integration/README.md."""

import asyncio
from uuid import UUID

import pytest
from sqlalchemy import text
from sqlalchemy.exc import DBAPIError, IntegrityError

from app.repositories.commands import SqlCommandRepository
from tests.integration.helpers import admin_exec, command_state, new_device, new_project

repo = SqlCommandRepository()


async def setup_device(db, make_user):
    owner = await make_user()
    device, credential = await new_device(db, owner, await new_project(db, owner))
    async with db.transaction() as conn:
        internal_id = (await conn.execute(text("SELECT CAST(id AS text) FROM fpga_cloud.devices WHERE public_id = :p"),
                                          {"p": device.public_id})).scalar_one()
    return owner, device, internal_id


async def enqueue(db, device, payload=None, command_type="request_identify", max_attempts=3):
    async with db.transaction() as conn:
        return await repo.enqueue(conn, device_public_id=device.public_id, command_type=command_type,
                                  payload=payload or {}, max_attempts=max_attempts)


async def claim(db, internal_id, lease_seconds=60):
    async with db.transaction() as conn:
        return await repo.claim_next(conn, device_id=internal_id, lease_seconds=lease_seconds)


# ------------------------------------------------------------------ enqueue

async def test_enqueue_roundtrips_a_jsonb_payload_as_a_dict(db, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    payload = {"a": {"b": [1, 2, {"c": None}]}, "text": "héllo 实验"}
    await enqueue(db, device, payload=payload, command_type="test_command")
    claimed = await claim(db, internal_id)
    assert isinstance(claimed.payload, dict) and claimed.payload == payload


async def test_enqueue_for_missing_or_deleted_project_devices_returns_none(db, make_user):
    owner, device, _ = await setup_device(db, make_user)
    async with db.transaction() as conn:
        assert await repo.enqueue(conn, device_public_id="DEV-999999", command_type="request_identify", payload={}, max_attempts=3) is None
        from app.repositories.projects import SqlProjectRepository
        await SqlProjectRepository().soft_delete(conn, owner_id=owner, public_id=device.project_public_id)
    assert await enqueue(db, device) is None


async def test_check_constraints_reject_bad_commands(db, make_user):
    _, device, _ = await setup_device(db, make_user)
    for kwargs in [dict(max_attempts=0), dict(max_attempts=11), dict(command_type="Bad Type"), dict(command_type="x"),
                   dict(payload={"a": "x" * 5000})]:
        with pytest.raises(IntegrityError):
            await enqueue(db, device, **kwargs)


# ------------------------------------------------------------------ claim / lease

async def test_claim_leases_the_oldest_command_once(db, admin, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    first, second = await enqueue(db, device), await enqueue(db, device)
    got = await claim(db, internal_id, lease_seconds=60)
    assert (got.id, got.attempts, got.max_attempts, got.status, got.command_type, got.payload) == (first, 1, 3, "leased", "request_identify", {})
    async with admin.begin() as conn:
        seconds_left = (await conn.execute(
            text("SELECT extract(epoch FROM (lease_expires_at - now())) FROM fpga_cloud.device_commands WHERE id = :i"),
            {"i": UUID(first)})).scalar_one()
    assert 50 < float(seconds_left) <= 60
    assert await claim(db, internal_id) is None  # one in flight: the second command waits
    async with db.transaction() as conn:
        await repo.complete(conn, command_id=first, status="succeeded", result=None, last_error=None)
    assert (await claim(db, internal_id)).id == second
    assert await claim(db, internal_id) is None


async def test_expired_leases_are_offered_again_with_the_next_attempt(db, admin, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    command_id = await enqueue(db, device)
    await claim(db, internal_id)
    assert await claim(db, internal_id) is None  # lease still valid
    await admin_exec(admin, "UPDATE fpga_cloud.device_commands SET lease_expires_at = now() - interval '1 second' WHERE id = :i", i=UUID(command_id))
    again = await claim(db, internal_id)
    assert (again.id, again.attempts) == (command_id, 2)


async def test_exhausted_expired_commands_are_failed_by_the_sweep_not_offered(db, admin, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    command_id = await enqueue(db, device, max_attempts=2)
    for _ in range(2):
        assert await claim(db, internal_id) is not None
        await admin_exec(admin, "UPDATE fpga_cloud.device_commands SET lease_expires_at = now() - interval '1 second' WHERE id = :i", i=UUID(command_id))
    assert await claim(db, internal_id) is None  # attempts == max: never offered a third time
    async with db.transaction() as conn:
        assert await repo.expire_exhausted(conn, device_id=internal_id) == 1
        assert await repo.expire_exhausted(conn, device_id=internal_id) == 0
    state = await command_state(admin, command_id)
    assert (state["status"], state["attempts"], state["last_error"]) == ("failed", 2, "lease expired; max attempts exceeded")
    assert state["completed_at"] is not None


async def test_concurrent_polls_never_receive_the_same_command(db, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    command_id = await enqueue(db, device)
    results = await asyncio.wait_for(asyncio.gather(*[claim(db, internal_id) for _ in range(8)]), timeout=30)
    winners = [r for r in results if r is not None]
    assert len(winners) == 1 and winners[0].id == command_id and winners[0].attempts == 1


async def test_concurrent_polls_lease_exactly_one_command_per_device(db, admin, make_user):
    """With 3 commands queued and 8 simultaneous polls, exactly ONE command may become in flight."""
    _, device, internal_id = await setup_device(db, make_user)
    ids = [await enqueue(db, device) for _ in range(3)]
    results = await asyncio.wait_for(asyncio.gather(*[claim(db, internal_id) for _ in range(8)]), timeout=30)
    winners = [r for r in results if r is not None]
    assert len(winners) == 1 and winners[0].id == ids[0] and winners[0].attempts == 1
    states = [(await command_state(admin, i))["status"] for i in ids]
    assert states == ["leased", "pending", "pending"]


async def test_an_expired_lease_frees_the_slot_and_the_older_command_returns_first(db, admin, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    first, second = await enqueue(db, device), await enqueue(db, device)
    await claim(db, internal_id)
    assert await claim(db, internal_id) is None
    await admin_exec(admin, "UPDATE fpga_cloud.device_commands SET lease_expires_at = now() - interval '1 second' WHERE id = :i", i=UUID(first))
    again = await claim(db, internal_id)
    assert (again.id, again.attempts) == (first, 2)
    assert await claim(db, internal_id) is None  # still only one in flight
    assert (await command_state(admin, second))["status"] == "pending"


async def test_a_command_backing_off_does_not_block_newer_commands(db, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    first, second = await enqueue(db, device), await enqueue(db, device)
    await claim(db, internal_id)
    async with db.transaction() as conn:
        await repo.schedule_retry(conn, command_id=first, delay_seconds=300, result=None, last_error="busy")
    assert (await claim(db, internal_id)).id == second


async def test_the_in_flight_limit_is_per_device_and_devices_do_not_block_each_other(db, make_user):
    owner, device_a, internal_a = await setup_device(db, make_user)
    device_b, _ = await new_device(db, owner, device_a.project_public_id, "B")
    async with db.transaction() as conn:
        internal_b = (await conn.execute(text("SELECT CAST(id AS text) FROM fpga_cloud.devices WHERE public_id = :p"),
                                         {"p": device_b.public_id})).scalar_one()
    await enqueue(db, device_a), await enqueue(db, device_b)
    results = await asyncio.wait_for(asyncio.gather(claim(db, internal_a), claim(db, internal_b)), timeout=30)
    assert all(r is not None for r in results)


async def test_a_device_cannot_claim_another_devices_commands(db, make_user):
    owner, device_a, internal_a = await setup_device(db, make_user)
    device_b, _ = await new_device(db, owner, device_a.project_public_id, "B")
    async with db.transaction() as conn:
        internal_b = (await conn.execute(text("SELECT CAST(id AS text) FROM fpga_cloud.devices WHERE public_id = :p"),
                                         {"p": device_b.public_id})).scalar_one()
    await enqueue(db, device_a)
    assert await claim(db, internal_b) is None
    assert await claim(db, internal_a) is not None


# ------------------------------------------------------------------ acknowledgment writes

async def test_get_for_device_is_scoped_to_the_device(db, make_user):
    owner, device_a, internal_a = await setup_device(db, make_user)
    device_b, _ = await new_device(db, owner, device_a.project_public_id, "B")
    async with db.transaction() as conn:
        internal_b = (await conn.execute(text("SELECT CAST(id AS text) FROM fpga_cloud.devices WHERE public_id = :p"),
                                         {"p": device_b.public_id})).scalar_one()
    command_id = await enqueue(db, device_a)
    async with db.transaction() as conn:
        assert (await repo.get_for_device(conn, device_id=internal_a, command_id=command_id)).id == command_id
        assert await repo.get_for_device(conn, device_id=internal_b, command_id=command_id) is None


async def test_complete_stores_result_and_error(db, admin, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    command_id = await enqueue(db, device)
    await claim(db, internal_id)
    async with db.transaction() as conn:
        await repo.complete(conn, command_id=command_id, status="succeeded", result={"fpga": "ok"}, last_error=None)
    state = await command_state(admin, command_id)
    assert state["status"] == "succeeded" and state["completed_at"] is not None
    assert state["result"] in ({"fpga": "ok"}, '{"fpga":"ok"}')  # admin driver may return jsonb as text


async def test_retry_schedule_delays_the_next_offer(db, admin, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    command_id = await enqueue(db, device)
    await claim(db, internal_id)
    async with db.transaction() as conn:
        await repo.schedule_retry(conn, command_id=command_id, delay_seconds=30, result=None, last_error="uart timeout")
    state = await command_state(admin, command_id)
    assert (state["status"], state["last_error"], state["lease_expires_at"], state["leased_at"]) == ("pending", "uart timeout", None, None)
    assert await claim(db, internal_id) is None  # backing off for 30 s
    await admin_exec(admin, "UPDATE fpga_cloud.device_commands SET available_at = now() - interval '1 second' WHERE id = :i", i=UUID(command_id))
    again = await claim(db, internal_id)
    assert (again.id, again.attempts) == (command_id, 2)


async def test_check_constraints_protect_the_state_machine(db, admin, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    command_id = await enqueue(db, device)
    with pytest.raises(IntegrityError):  # unknown status
        async with db.transaction() as conn:
            await repo.complete(conn, command_id=command_id, status="weird", result=None, last_error=None)
    with pytest.raises(IntegrityError):  # attempts may never exceed max_attempts
        await admin_exec(admin, "UPDATE fpga_cloud.device_commands SET attempts = 99 WHERE id = :i", i=UUID(command_id))
    with pytest.raises(IntegrityError):  # leased needs lease timestamps
        await admin_exec(admin, "UPDATE fpga_cloud.device_commands SET status = 'leased' WHERE id = :i", i=UUID(command_id))


# ------------------------------------------------------------------ least privilege and cascade

async def test_the_app_role_cannot_forge_command_state_or_rewrite_commands(db, make_user):
    _, device, internal_id = await setup_device(db, make_user)
    command_id = await enqueue(db, device)
    for statement in [
        "INSERT INTO fpga_cloud.device_commands (device_id, command_type, status) VALUES (gen_random_uuid(), 'request_identify', 'succeeded')",
        "INSERT INTO fpga_cloud.device_commands (device_id, command_type, attempts) VALUES (gen_random_uuid(), 'request_identify', 2)",
        f"UPDATE fpga_cloud.device_commands SET command_type = 'other_type' WHERE id = '{command_id}'",
        f"UPDATE fpga_cloud.device_commands SET payload = '{{}}' WHERE id = '{command_id}'",
        f"UPDATE fpga_cloud.device_commands SET max_attempts = 10 WHERE id = '{command_id}'",
        f"UPDATE fpga_cloud.device_commands SET device_id = gen_random_uuid() WHERE id = '{command_id}'",
    ]:
        with pytest.raises(DBAPIError) as excinfo:
            async with db.transaction() as conn:
                await conn.execute(text(statement))
        assert "permission denied" in str(excinfo.value).lower(), statement


async def test_deleting_the_user_cascades_to_devices_and_commands(db, admin, make_user):
    owner, device, _ = await setup_device(db, make_user)
    command_id = await enqueue(db, device)
    await admin_exec(admin, "DELETE FROM auth.users WHERE id = :o", o=UUID(owner))
    async with admin.begin() as conn:
        remaining = (await conn.execute(text("SELECT count(*) FROM fpga_cloud.device_commands WHERE id = :i"), {"i": UUID(command_id)})).scalar_one()
    assert remaining == 0
