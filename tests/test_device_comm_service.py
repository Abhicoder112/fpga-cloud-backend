"""Heartbeat / identify service tests with in-memory fakes (no database, no HTTP)."""

from app.core.security import generate_device_credential, hash_device_credential
from app.errors import DeviceNotFoundError, InvalidDeviceCredentialError
from app.services.device_comm import DeviceCommService, HeartbeatData, IdentifyData
from app.services.devices import DeviceService
from app.services.projects import ProjectService
from tests.fakes import (
    ALICE, BOB, FakeDb, InMemoryDeviceCommRepository, InMemoryDeviceRepository, InMemoryProjectRepository,
)


class World:
    def __init__(self):
        self.db = FakeDb()
        self.projects_repo = InMemoryProjectRepository()
        self.devices_repo = InMemoryDeviceRepository(self.projects_repo)
        self.projects = ProjectService(self.db, self.projects_repo)
        self.devices = DeviceService(self.db, self.devices_repo)
        self.comm = DeviceCommService(self.db, InMemoryDeviceCommRepository(self.devices_repo))

    async def device(self, project=None, name="Bench 1"):
        project = project or (await self.projects.create(owner_id=ALICE, name="lab", description=None)).public_id
        registered = await self.devices.register(
            owner_id=ALICE, project_public_id=project, name=name, description=None, esp32_model="ESP32",
            fpga_board="RealDigital Boolean", fpga_family=None, fpga_part=None)
        return registered.device.public_id, hash_device_credential(registered.credential), project

    def record(self, device_id):
        return self.devices_repo.devices[device_id]


def hb(device_id, **overrides):
    data = dict(device_id=device_id, firmware_version="1.0.0", wifi_connected=True, fpga_connected=False)
    data.update(overrides)
    return HeartbeatData(**data)


IDENT = dict(board="RealDigital Boolean", family="Spartan-7", part="XC7S50", protocol_version="1")


async def expect_auth_failure(coro):
    try:
        await coro
    except InvalidDeviceCredentialError as exc:
        assert (exc.status_code, exc.code) == (401, "invalid_device_credential")
        return exc
    raise AssertionError("expected InvalidDeviceCredentialError")


# ------------------------------------------------------------------ authentication

async def test_heartbeat_with_valid_credential_records_state():
    w = World()
    device_id, cred_hash, _ = await w.device()
    result = await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id, fpga_connected=False))
    rec = w.record(device_id)
    assert result.status == "online" and result.last_seen == w.devices_repo.now
    assert (rec["firmware_version"], rec["wifi_connected"], rec["fpga_connected"]) == ("1.0.0", True, False)
    assert rec["first_seen_at"] == rec["last_seen_at"]


async def test_unknown_and_wrong_credentials_fail_identically():
    w = World()
    device_id, _, _ = await w.device()
    first = await expect_auth_failure(w.comm.heartbeat(
        credential_hash=hash_device_credential(generate_device_credential()), data=hb(device_id)))
    second = await expect_auth_failure(w.comm.heartbeat(credential_hash="0" * 64, data=hb(device_id)))
    assert first.message == second.message
    assert w.record(device_id).get("last_seen_at") is None


async def test_device_id_alone_never_authenticates():
    w = World()
    device_a, hash_a, project = await w.device()
    device_b, hash_b, _ = await w.device(project, name="Bench 2")
    # A's credential cannot act for B, in either direction, for either endpoint.
    await expect_auth_failure(w.comm.heartbeat(credential_hash=hash_a, data=hb(device_b)))
    await expect_auth_failure(w.comm.heartbeat(credential_hash=hash_b, data=hb(device_a)))
    await expect_auth_failure(w.comm.identify(credential_hash=hash_a, device_public_id=device_b, data=IdentifyData(**IDENT)))
    assert w.record(device_a).get("last_seen_at") is None and w.record(device_b).get("last_seen_at") is None
    await w.comm.heartbeat(credential_hash=hash_a, data=hb(device_a))
    assert w.record(device_a)["last_seen_at"] is not None and w.record(device_b).get("last_seen_at") is None


async def test_nonexistent_device_id_with_valid_credential_is_the_same_failure():
    w = World()
    _, cred_hash, _ = await w.device()
    await expect_auth_failure(w.comm.heartbeat(credential_hash=cred_hash, data=hb("DEV-000099")))


async def test_devices_of_deleted_projects_are_locked_out():
    w = World()
    device_id, cred_hash, project = await w.device()
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id))
    await w.projects.delete(owner_id=ALICE, public_id=project)
    await expect_auth_failure(w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id)))
    await expect_auth_failure(w.comm.identify(credential_hash=cred_hash, device_public_id=device_id, data=IdentifyData(**IDENT)))


async def test_every_operation_authenticates_inside_its_transaction_and_rolls_back_on_failure():
    w = World()
    device_id, cred_hash, _ = await w.device()
    committed, rolled_back = w.db.committed, w.db.rolled_back
    await expect_auth_failure(w.comm.heartbeat(credential_hash="1" * 64, data=hb(device_id)))
    assert (w.db.committed, w.db.rolled_back) == (committed, rolled_back + 1)
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id))
    assert w.db.committed == committed + 1 and w.db.open_transactions == 0


# ------------------------------------------------------------------ heartbeat behaviour

async def test_first_seen_is_set_once_and_duplicate_heartbeats_are_harmless():
    w = World()
    device_id, cred_hash, _ = await w.device()
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id))
    first_seen = w.record(device_id)["first_seen_at"]
    from datetime import timedelta
    w.devices_repo.now += timedelta(seconds=30)
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id))
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id))
    rec = w.record(device_id)
    assert rec["first_seen_at"] == first_seen and rec["last_seen_at"] == w.devices_repo.now


async def test_heartbeat_identity_matched_and_mismatch():
    w = World()
    device_id, cred_hash, _ = await w.device()
    ok = hb(device_id, fpga_connected=True, fpga_board="RealDigital Boolean", fpga_family="Spartan-7",
            fpga_part="XC7S50", running_fpga_version="1.0")
    await w.comm.heartbeat(credential_hash=cred_hash, data=ok)
    rec = w.record(device_id)
    assert (rec["identity_status"], rec["identity_source"], rec["running_fpga_version"]) == ("matched", "heartbeat", "1.0")
    assert rec["identity_reported_at"] is not None
    wrong = hb(device_id, fpga_connected=True, fpga_board="RealDigital Boolean", fpga_family="Spartan-7", fpga_part="XC7A35T")
    await w.comm.heartbeat(credential_hash=cred_hash, data=wrong)
    assert w.record(device_id)["identity_status"] == "mismatch"


async def test_connected_without_identity_fields_leaves_identity_untouched():
    w = World()
    device_id, cred_hash, _ = await w.device()
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id, fpga_connected=True, running_fpga_version="1.0"))
    rec = w.record(device_id)
    assert rec["fpga_connected"] is True and rec["running_fpga_version"] == "1.0"
    assert rec.get("identity_source") is None and rec.get("identity_status", "unreported") == "unreported"


async def test_disconnected_fpga_clears_running_version_and_ignores_identity_fields():
    w = World()
    device_id, cred_hash, _ = await w.device()
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(device_id, fpga_connected=True, running_fpga_version="1.0"))
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(
        device_id, fpga_connected=False, running_fpga_version="9.9", fpga_board="X", fpga_family="Y", fpga_part="Z"))
    rec = w.record(device_id)
    assert rec["fpga_connected"] is False and rec["running_fpga_version"] is None
    assert rec.get("fpga_board") is None and rec.get("identity_source") is None


async def test_heartbeat_never_clears_identify_only_fields_and_keeps_identify_as_source():
    w = World()
    device_id, cred_hash, _ = await w.device()
    await w.comm.identify(credential_hash=cred_hash, device_public_id=device_id, data=IdentifyData(
        **IDENT, board_id="BOOLEAN-01", fpga_id="0x1A2B", hw_revision="A", design_version="1.0"))
    reported_at = w.record(device_id)["identity_reported_at"]
    from datetime import timedelta
    w.devices_repo.now += timedelta(seconds=30)
    await w.comm.heartbeat(credential_hash=cred_hash, data=hb(
        device_id, fpga_connected=True, fpga_board="RealDigital Boolean", fpga_family="Spartan-7", fpga_part="XC7S50"))
    rec = w.record(device_id)
    assert (rec["fpga_id"], rec["fpga_board_id"], rec["fpga_hw_revision"], rec["fpga_design_version"],
            rec["fpga_protocol_version"]) == ("0x1A2B", "BOOLEAN-01", "A", "1.0", "1")
    assert rec["identity_source"] == "identify" and rec["identity_reported_at"] == reported_at


# ------------------------------------------------------------------ identify behaviour

async def test_identify_statuses():
    w = World()
    device_id, cred_hash, _ = await w.device()
    async def identify(**overrides):
        return await w.comm.identify(credential_hash=cred_hash, device_public_id=device_id,
                                     data=IdentifyData(**{**IDENT, **overrides}))
    assert (await identify()).identity_status == "matched"
    assert (await identify(board=None, board_id="BOOLEAN-01")).identity_status == "partial"
    assert (await identify(part="XC7A35T")).identity_status == "mismatch"
    assert (await identify(board="Basys 3")).identity_status == "mismatch"
    assert w.record(device_id)["identity_status"] == "mismatch"  # the mismatch is recorded, not discarded


async def test_identify_stores_everything_overwrites_and_does_not_touch_last_seen():
    w = World()
    device_id, cred_hash, _ = await w.device()
    result = await w.comm.identify(credential_hash=cred_hash, device_public_id=device_id, data=IdentifyData(
        **IDENT, board_id="BOOLEAN-01", fpga_id="0x1A2B", hw_revision="A", design_version="1.0"))
    rec = w.record(device_id)
    assert (result.device_id, result.identity_status, result.recorded_at) == (device_id, "matched", w.devices_repo.now)
    assert (rec["fpga_id"], rec["fpga_board_id"], rec["fpga_protocol_version"], rec["identity_source"]) == (
        "0x1A2B", "BOOLEAN-01", "1", "identify")
    assert rec.get("last_seen_at") is None  # identify is not a heartbeat
    await w.comm.identify(credential_hash=cred_hash, device_public_id=device_id, data=IdentifyData(**IDENT))
    assert w.record(device_id)["fpga_id"] is None  # repeating overwrites with what was sent


# ------------------------------------------------------------------ user-facing status

async def test_status_reports_pending_command_count_and_is_owner_scoped():
    w = World()
    device_id, cred_hash, _ = await w.device()
    w.devices_repo.open_commands[device_id] = 2
    row, pending = await w.devices.get_status(owner_id=ALICE, device_public_id=device_id)
    assert pending == 2 and row.public_id == device_id
    try:
        await w.devices.get_status(owner_id=BOB, device_public_id=device_id)
    except DeviceNotFoundError:
        return
    raise AssertionError("expected DeviceNotFoundError")
