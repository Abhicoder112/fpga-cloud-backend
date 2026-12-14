"""Command polling / lease / retry / acknowledgment tests with in-memory fakes and a controllable
clock (no database, no HTTP). They verify the state machine and service logic; the SQL itself is
only covered by tests/integration."""

from datetime import timedelta

from app.errors import (
    BadRequestError, CommandNotFoundError, CommandStateConflictError, DeviceNotFoundError,
    InvalidDeviceCredentialError,
)
from app.services.commands import CommandService
from tests.fakes import InMemoryCommandRepository, InMemoryDeviceCommRepository
from tests.test_device_comm_service import World, hb


class CmdWorld(World):
    def __init__(self, lease=60, max_attempts=3, backoff=15):
        super().__init__()
        self.commands_repo = InMemoryCommandRepository(self.devices_repo)
        self.cmd = CommandService(
            self.db, InMemoryDeviceCommRepository(self.devices_repo), self.commands_repo,
            lease_seconds=lease, max_attempts=max_attempts, retry_backoff_seconds=backoff)

    def advance(self, seconds):
        self.devices_repo.now += timedelta(seconds=seconds)

    def stored(self, command_id):
        return self.commands_repo.commands[command_id]

    async def poll(self, device_id, cred_hash):
        return await self.cmd.next_command(credential_hash=cred_hash, device_public_id=device_id)

    async def ack(self, device_id, cred_hash, command_id, attempt, outcome="succeeded", **kw):
        args = dict(result=None, error_message=None, retryable=False)
        args.update(kw)
        return await self.cmd.acknowledge(credential_hash=cred_hash, device_public_id=device_id,
                                          command_id=command_id, attempt=attempt, outcome=outcome, **args)


async def expect(coro, exc_type):
    try:
        await coro
    except exc_type as exc:
        return exc
    raise AssertionError(f"expected {exc_type.__name__}")


async def make_world(w=None, n=1):
    w = w or CmdWorld()
    device_id, cred_hash, project = await w.device()
    ids = [await w.cmd.enqueue(device_public_id=device_id, command_type="request_identify") for _ in range(n)]
    return w, device_id, cred_hash, project, ids


# ------------------------------------------------------------------ enqueue

async def test_enqueue_validates_type_and_payload():
    w, device_id, *_ = await make_world(n=0)
    await expect(w.cmd.enqueue(device_public_id=device_id, command_type="format_disk"), BadRequestError)
    await expect(w.cmd.enqueue(device_public_id=device_id, command_type="request_identify", payload={"a": 1}), BadRequestError)
    await expect(w.cmd.enqueue(device_public_id=device_id, command_type="request_identify", payload={"a": "x" * 5000}), BadRequestError)
    await expect(w.cmd.enqueue(device_public_id=device_id, command_type="request_identify", payload={"a": "\x00"}), BadRequestError)
    assert w.commands_repo.commands == {}


async def test_enqueue_for_unknown_or_deleted_project_device_is_not_found():
    w, device_id, _, project, _ = await make_world(n=0)
    await expect(w.cmd.enqueue(device_public_id="DEV-000099", command_type="request_identify"), DeviceNotFoundError)
    await w.projects.delete(owner_id="11111111-1111-4111-8111-111111111111", public_id=project)
    await expect(w.cmd.enqueue(device_public_id=device_id, command_type="request_identify"), DeviceNotFoundError)


# ------------------------------------------------------------------ polling and leases

async def test_empty_queue_returns_none():
    w, device_id, cred_hash, *_ = await make_world(n=0)
    assert await w.poll(device_id, cred_hash) is None


async def test_poll_leases_the_oldest_command_first_with_attempt_one():
    w, device_id, cred_hash, _, ids = await make_world(n=2)
    first = await w.poll(device_id, cred_hash)
    assert (first.id, first.command_type, first.payload, first.attempts, first.max_attempts, first.status) == (
        ids[0], "request_identify", {}, 1, 3, "leased")
    assert first.lease_expires_at == w.devices_repo.now + timedelta(seconds=60)
    assert await w.poll(device_id, cred_hash) is None  # one in flight: the second command waits
    await w.ack(device_id, cred_hash, first.id, 1)
    assert (await w.poll(device_id, cred_hash)).id == ids[1]


# ------------------------------------------------------------------ at most one in-flight command per device

async def test_only_one_command_is_in_flight_per_device():
    w, device_id, cred_hash, _, ids = await make_world(n=3)
    first = await w.poll(device_id, cred_hash)
    for _ in range(3):
        w.advance(10)
        assert await w.poll(device_id, cred_hash) is None
    assert sum(1 for c in w.commands_repo.commands.values() if c["status"] == "leased") == 1
    await w.ack(device_id, cred_hash, first.id, 1)
    assert (await w.poll(device_id, cred_hash)).id == ids[1]
    assert await w.poll(device_id, cred_hash) is None


async def test_a_finished_or_failed_command_frees_the_slot():
    w, device_id, cred_hash, _, ids = await make_world(n=3)
    first = await w.poll(device_id, cred_hash)
    await w.ack(device_id, cred_hash, first.id, 1, "failed", error_message="no fpga")  # terminal failure
    second = await w.poll(device_id, cred_hash)
    assert second.id == ids[1]
    await w.ack(device_id, cred_hash, second.id, 1)
    assert (await w.poll(device_id, cred_hash)).id == ids[2]


async def test_an_expired_lease_frees_the_slot_and_the_older_command_comes_back_first():
    w, device_id, cred_hash, _, ids = await make_world(n=2)
    await w.poll(device_id, cred_hash)
    w.advance(60)
    again = await w.poll(device_id, cred_hash)
    assert (again.id, again.attempts) == (ids[0], 2)  # redelivered before any newer command
    assert await w.poll(device_id, cred_hash) is None


async def test_exhaustion_unblocks_newer_commands_in_the_same_poll():
    w, device_id, cred_hash, _, ids = await make_world(n=2)
    for _ in range(3):
        await w.poll(device_id, cred_hash)
        w.advance(60)
    got = await w.poll(device_id, cred_hash)  # sweeps the exhausted first command, then offers the second
    assert got.id == ids[1] and w.stored(ids[0])["status"] == "failed"


async def test_a_command_backing_off_does_not_block_newer_commands():
    w, device_id, cred_hash, _, ids = await make_world(n=2)
    first = await w.poll(device_id, cred_hash)
    await w.ack(device_id, cred_hash, first.id, 1, "failed", retryable=True)  # pending, backing off 15 s
    second = await w.poll(device_id, cred_hash)
    assert second.id == ids[1]
    await w.ack(device_id, cred_hash, second.id, 1)
    w.advance(15)
    assert (await w.poll(device_id, cred_hash)).attempts == 2 and w.stored(ids[0])["status"] == "leased"


async def test_the_in_flight_limit_is_per_device_not_global():
    w, device_a, hash_a, project, _ = await make_world()
    device_b, hash_b, _ = await w.device(project, name="Other")
    await w.cmd.enqueue(device_public_id=device_b, command_type="request_identify")
    assert (await w.poll(device_a, hash_a)) is not None
    assert (await w.poll(device_b, hash_b)) is not None  # B is not blocked by A's in-flight command


async def test_a_leased_command_is_not_offered_again_until_its_lease_expires():
    w, device_id, cred_hash, _, ids = await make_world()
    await w.poll(device_id, cred_hash)
    w.advance(59)
    assert await w.poll(device_id, cred_hash) is None
    w.advance(1)  # exactly at expiry
    again = await w.poll(device_id, cred_hash)
    assert (again.id, again.attempts) == (ids[0], 2)


async def test_fetching_never_silently_loses_a_command():
    """The response is lost (device never acks): the command comes back until attempts run out."""
    w, device_id, cred_hash, _, ids = await make_world()
    attempts = []
    for _ in range(3):
        got = await w.poll(device_id, cred_hash)
        attempts.append(got.attempts)
        w.advance(60)
    assert attempts == [1, 2, 3]
    assert w.stored(ids[0])["status"] == "leased"  # nothing has marked it lost yet


async def test_exhausted_expired_commands_are_failed_with_a_reason_on_the_next_poll():
    w, device_id, cred_hash, _, ids = await make_world()
    for _ in range(3):
        await w.poll(device_id, cred_hash)
        w.advance(60)
    assert await w.poll(device_id, cred_hash) is None
    stored = w.stored(ids[0])
    assert (stored["status"], stored["attempts"], stored["last_error"]) == ("failed", 3, "lease expired; max attempts exceeded")
    assert stored["completed_at"] is not None


async def test_an_exhausted_command_does_not_block_newer_ones():
    w, device_id, cred_hash, _, ids = await make_world()
    for _ in range(3):
        await w.poll(device_id, cred_hash)
        w.advance(60)
    newer = await w.cmd.enqueue(device_public_id=device_id, command_type="request_identify")
    got = await w.poll(device_id, cred_hash)
    assert got.id == newer and w.stored(ids[0])["status"] == "failed"


async def test_devices_only_see_their_own_commands():
    w, device_a, hash_a, project, _ = await make_world()
    device_b, hash_b, _ = await w.device(project, name="Other")
    assert await w.poll(device_b, hash_b) is None
    assert (await w.poll(device_a, hash_a)) is not None


# ------------------------------------------------------------------ acknowledgment

async def test_ack_success_finishes_the_command_and_stores_the_result():
    w, device_id, cred_hash, _, ids = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    result = await w.ack(device_id, cred_hash, cmd.id, cmd.attempts, result={"fpga": "ok"})
    assert (result.command_id, result.status, result.attempts) == (ids[0], "succeeded", 1)
    stored = w.stored(ids[0])
    assert (stored["status"], stored["result"], stored["last_error"]) == ("succeeded", {"fpga": "ok"}, None)
    w.advance(3600)
    assert await w.poll(device_id, cred_hash) is None  # done means done


async def test_repeating_an_ack_is_idempotent_and_changes_nothing():
    w, device_id, cred_hash, _, _ = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    first = await w.ack(device_id, cred_hash, cmd.id, 1)
    completed_at = w.stored(cmd.id)["completed_at"]
    w.advance(5)
    again = await w.ack(device_id, cred_hash, cmd.id, 1)
    assert again == first and w.stored(cmd.id)["completed_at"] == completed_at


async def test_conflicting_acks_are_409_and_roll_back():
    w, device_id, cred_hash, _, _ = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    await w.ack(device_id, cred_hash, cmd.id, 1, "succeeded")
    rolled_back = w.db.rolled_back
    exc = await expect(w.ack(device_id, cred_hash, cmd.id, 1, "failed"), CommandStateConflictError)
    assert (exc.status_code, exc.code) == (409, "command_state_conflict")
    assert w.db.rolled_back == rolled_back + 1 and w.stored(cmd.id)["status"] == "succeeded"


async def test_wrong_attempt_numbers_are_409():
    w, device_id, cred_hash, _, _ = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    await expect(w.ack(device_id, cred_hash, cmd.id, 2), CommandStateConflictError)  # future attempt
    w.advance(60)
    await w.poll(device_id, cred_hash)  # re-leased: now attempt 2
    await expect(w.ack(device_id, cred_hash, cmd.id, 1), CommandStateConflictError)  # stale attempt
    assert (await w.ack(device_id, cred_hash, cmd.id, 2)).status == "succeeded"


async def test_a_late_ack_is_accepted_if_the_command_was_not_re_leased_yet():
    w, device_id, cred_hash, _, _ = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    w.advance(120)  # lease long expired, but nobody polled again
    assert (await w.ack(device_id, cred_hash, cmd.id, 1)).status == "succeeded"


async def test_a_command_that_was_never_leased_cannot_be_acked():
    w, device_id, cred_hash, _, ids = await make_world()
    await expect(w.ack(device_id, cred_hash, ids[0], 1), CommandStateConflictError)


async def test_retryable_failure_requeues_after_a_linear_backoff():
    w, device_id, cred_hash, _, ids = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    result = await w.ack(device_id, cred_hash, cmd.id, 1, "failed", retryable=True, error_message="uart timeout")
    assert (result.status, result.attempts) == ("pending", 1)
    stored = w.stored(ids[0])
    assert stored["last_error"] == "uart timeout" and stored["available_at"] == w.devices_repo.now + timedelta(seconds=15)
    assert stored["lease_expires_at"] is None
    w.advance(14)
    assert await w.poll(device_id, cred_hash) is None  # still backing off
    w.advance(1)
    second = await w.poll(device_id, cred_hash)
    assert second.attempts == 2
    again = await w.ack(device_id, cred_hash, second.id, 2, "failed", retryable=True)
    assert stored["available_at"] == w.devices_repo.now + timedelta(seconds=30)  # 15 * attempt 2
    assert again.status == "pending"


async def test_retry_ack_repeated_is_idempotent():
    w, device_id, cred_hash, _, _ = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    first = await w.ack(device_id, cred_hash, cmd.id, 1, "failed", retryable=True)
    assert await w.ack(device_id, cred_hash, cmd.id, 1, "failed", retryable=True) == first


async def test_retryable_failure_on_the_last_attempt_fails_the_command():
    w, device_id, cred_hash, _, ids = await make_world()
    for attempt in (1, 2, 3):
        cmd = await w.poll(device_id, cred_hash)
        assert cmd.attempts == attempt
        result = await w.ack(device_id, cred_hash, cmd.id, attempt, "failed", retryable=True, error_message="boom")
        w.advance(60)
    assert result.status == "failed"
    assert w.stored(ids[0])["status"] == "failed" and await w.poll(device_id, cred_hash) is None


async def test_non_retryable_failure_is_terminal_immediately():
    w, device_id, cred_hash, _, ids = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    result = await w.ack(device_id, cred_hash, cmd.id, 1, "failed", error_message="no fpga")
    assert result.status == "failed" and w.stored(ids[0])["last_error"] == "no fpga"
    w.advance(3600)
    assert await w.poll(device_id, cred_hash) is None


async def test_unknown_and_foreign_commands_are_404():
    w, device_a, hash_a, project, ids = await make_world()
    device_b, hash_b, _ = await w.device(project, name="Other")
    await w.poll(device_a, hash_a)
    await expect(w.ack(device_a, hash_a, "30000000-0000-4000-8000-000000000001", 1), CommandNotFoundError)
    exc = await expect(w.ack(device_b, hash_b, ids[0], 1), CommandNotFoundError)  # B cannot ack A's command
    assert exc.code == "command_not_found"
    assert w.stored(ids[0])["status"] == "leased"


# ------------------------------------------------------------------ authentication

async def test_authentication_failures_lease_and_change_nothing():
    w, device_a, hash_a, project, ids = await make_world()
    device_b, hash_b, _ = await w.device(project, name="Other")
    bad = [(device_a, "0" * 64), (device_a, hash_b), (device_b, hash_a), ("DEV-000099", hash_a)]
    for device_id, cred_hash in bad:
        await expect(w.poll(device_id, cred_hash), InvalidDeviceCredentialError)
        await expect(w.ack(device_id, cred_hash, ids[0], 1), InvalidDeviceCredentialError)
    assert w.stored(ids[0])["attempts"] == 0 and w.stored(ids[0])["status"] == "pending"


async def test_devices_of_deleted_projects_cannot_poll_or_ack():
    w, device_id, cred_hash, project, ids = await make_world()
    cmd = await w.poll(device_id, cred_hash)
    await w.projects.delete(owner_id="11111111-1111-4111-8111-111111111111", public_id=project)
    await expect(w.poll(device_id, cred_hash), InvalidDeviceCredentialError)
    await expect(w.ack(device_id, cred_hash, cmd.id, 1), InvalidDeviceCredentialError)


# ------------------------------------------------------------------ user-visible counts

async def test_pending_commands_count_follows_the_lifecycle():
    w, device_id, cred_hash, _, _ = await make_world(n=2)
    owner = "11111111-1111-4111-8111-111111111111"
    count = lambda: w.devices.get_status(owner_id=owner, device_public_id=device_id)
    assert (await count())[1] == 2
    cmd = await w.poll(device_id, cred_hash)
    assert (await count())[1] == 2  # leased still counts
    await w.ack(device_id, cred_hash, cmd.id, 1)
    assert (await count())[1] == 1
