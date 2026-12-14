"""In-memory test doubles. They import only the standard library and small app modules, so
they work without a database. NOTE: they verify service/router behaviour, NOT SQL. The
SQL itself (owner filters, soft delete, grants) is only covered by tests/integration."""

from __future__ import annotations

from contextlib import asynccontextmanager
from datetime import datetime, timedelta, timezone
from typing import Any

from app.core.jwt_verifier import VerifiedUser
from app.errors import ForbiddenError, InvalidTokenError, TokenExpiredError
from app.repositories.rows import ProjectRow

ALICE = "11111111-1111-4111-8111-111111111111"
BOB = "22222222-2222-4222-8222-222222222222"
USERS = {"alice": ALICE, "bob": BOB}


class FakeDb:
    """Stands in for app.db.session.Database."""

    def __init__(self, fail_ping: bool = False) -> None:
        self.fail_ping = fail_ping
        self.open_transactions = 0
        self.committed = 0
        self.rolled_back = 0

    @asynccontextmanager
    async def transaction(self):
        self.open_transactions += 1
        try:
            yield None
            self.committed += 1
        except BaseException:
            self.rolled_back += 1
            raise
        finally:
            self.open_transactions -= 1

    async def ping(self) -> None:
        if self.fail_ping:
            from app.errors import DatabaseUnavailableError

            raise DatabaseUnavailableError()

    async def startup_checks(self) -> None:
        pass

    async def dispose(self) -> None:
        pass


class FakeVerifier:
    """Tokens: 'alice', 'bob' (valid users), 'expired', 'anon', anything else is invalid."""

    async def verify(self, token: str) -> VerifiedUser:
        if token in USERS:
            return VerifiedUser(
                id=USERS[token], email=f"{token}@example.edu", role="authenticated",
                expires_at=datetime(2026, 12, 10, 13, 0, 0, tzinfo=timezone.utc),
            )
        if token == "expired":
            raise TokenExpiredError()
        if token == "anon":
            raise ForbiddenError("Anonymous users are not allowed.")
        raise InvalidTokenError()


class InMemoryProjectRepository:
    def __init__(self) -> None:
        self._rows: dict[str, dict[str, Any]] = {}
        self._sequence = 0
        self._clock = datetime(2026, 12, 1, tzinfo=timezone.utc)
        self.device_counts: dict[str, int] = {}

    def _tick(self) -> datetime:
        self._clock += timedelta(seconds=1)
        return self._clock

    def _row(self, record: dict[str, Any]) -> ProjectRow:
        return ProjectRow(
            id=record["id"], public_id=record["public_id"], name=record["name"],
            description=record["description"], device_count=self.device_counts.get(record["public_id"], 0),
            created_at=record["created_at"], updated_at=record["updated_at"],
        )

    def _visible(self, owner_id: str, public_id: str) -> dict[str, Any] | None:
        record = self._rows.get(public_id)
        if record and record["owner_id"] == owner_id and record["deleted_at"] is None:
            return record
        return None

    async def create(self, conn, *, owner_id, name, description):
        self._sequence += 1
        public_id = f"PRJ-{self._sequence:06d}"
        now = self._tick()
        self._rows[public_id] = {
            "id": f"00000000-0000-4000-8000-{self._sequence:012d}", "public_id": public_id,
            "owner_id": owner_id, "name": name, "description": description,
            "created_at": now, "updated_at": now, "deleted_at": None,
        }
        return self._row(self._rows[public_id])

    async def list_for_owner(self, conn, *, owner_id, limit, offset):
        mine = [r for r in self._rows.values() if r["owner_id"] == owner_id and r["deleted_at"] is None]
        mine.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return [self._row(r) for r in mine[offset: offset + limit]], len(mine)

    async def get(self, conn, *, owner_id, public_id):
        record = self._visible(owner_id, public_id)
        return self._row(record) if record else None

    async def update(self, conn, *, owner_id, public_id, changes):
        record = self._visible(owner_id, public_id)
        if record is None:
            return None
        record.update(changes)
        record["updated_at"] = self._tick()
        return self._row(record)

    async def soft_delete(self, conn, *, owner_id, public_id):
        record = self._visible(owner_id, public_id)
        if record is None:
            return False
        record["deleted_at"] = self._tick()
        return True


# --------------------------------------------------------------------------- devices

from app.repositories.rows import DeviceRow  # noqa: E402


class InMemoryDeviceRepository:
    """Shares ownership/soft-delete state with InMemoryProjectRepository, like the real join."""

    def __init__(self, projects: InMemoryProjectRepository) -> None:
        self._projects = projects
        self.devices: dict[str, dict[str, Any]] = {}
        self._sequence = 0
        self._clock = datetime(2026, 12, 2, tzinfo=timezone.utc)
        self.now = datetime(2026, 12, 10, 12, 0, 0, tzinfo=timezone.utc)
        self.open_commands: dict[str, int] = {}

    def _tick(self) -> datetime:
        self._clock += timedelta(seconds=1)
        return self._clock

    def _row(self, rec: dict[str, Any]) -> DeviceRow:
        return DeviceRow(
            id=rec["id"], public_id=rec["public_id"], project_public_id=rec["project_public_id"],
            name=rec["name"], description=rec["description"], esp32_model=rec["esp32_model"],
            declared_fpga_board=rec["declared_board"], declared_fpga_family=rec["declared_family"],
            declared_fpga_part=rec["declared_part"], last_seen_at=rec.get("last_seen_at"),
            firmware_version=rec.get("firmware_version"), wifi_connected=rec.get("wifi_connected"),
            fpga_connected=rec.get("fpga_connected"), running_fpga_version=rec.get("running_fpga_version"),
            identity_status=rec.get("identity_status", "unreported"), fpga_board=rec.get("fpga_board"),
            fpga_family=rec.get("fpga_family"), fpga_part=rec.get("fpga_part"), fpga_id=rec.get("fpga_id"),
            fpga_board_id=rec.get("fpga_board_id"), fpga_hw_revision=rec.get("fpga_hw_revision"),
            fpga_design_version=rec.get("fpga_design_version"),
            fpga_protocol_version=rec.get("fpga_protocol_version"), identity_source=rec.get("identity_source"),
            identity_reported_at=rec.get("identity_reported_at"), created_at=rec["created_at"],
            updated_at=rec["updated_at"], db_now=self.now,
        )

    def _visible(self, owner_id: str, device_public_id: str) -> dict[str, Any] | None:
        rec = self.devices.get(device_public_id)
        if rec is None:
            return None
        return rec if self._projects._visible(owner_id, rec["project_public_id"]) is not None else None

    async def project_exists(self, conn, *, owner_id, project_public_id):
        return self._projects._visible(owner_id, project_public_id) is not None

    async def create(self, conn, *, owner_id, project_public_id, name, description, esp32_model,
                     declared_board, declared_family, declared_part, credential_hash):
        if self._projects._visible(owner_id, project_public_id) is None:
            return None
        self._sequence += 1
        public_id = f"DEV-{self._sequence:06d}"
        now = self._tick()
        self.devices[public_id] = {
            "id": f"10000000-0000-4000-8000-{self._sequence:012d}", "public_id": public_id,
            "project_public_id": project_public_id, "name": name, "description": description,
            "esp32_model": esp32_model, "declared_board": declared_board, "declared_family": declared_family,
            "declared_part": declared_part, "credential_hash": credential_hash,
            "credential_issued_at": now, "created_at": now, "updated_at": now,
        }
        counts = self._projects.device_counts
        counts[project_public_id] = counts.get(project_public_id, 0) + 1
        return self._row(self.devices[public_id]), now

    async def list_for_owner(self, conn, *, owner_id, limit, offset, project_public_id=None):
        mine = [
            r for r in self.devices.values()
            if self._visible(owner_id, r["public_id"]) is not None
            and (project_public_id is None or r["project_public_id"] == project_public_id)
        ]
        mine.sort(key=lambda r: (r["created_at"], r["id"]), reverse=True)
        return [self._row(r) for r in mine[offset: offset + limit]], len(mine)

    async def get(self, conn, *, owner_id, device_public_id):
        rec = self._visible(owner_id, device_public_id)
        return self._row(rec) if rec else None

    async def count_open_commands(self, conn, *, owner_id, device_public_id):
        linked = getattr(self, "command_repo", None)
        if linked is not None:
            return sum(1 for c in linked.commands.values()
                       if c["device_public_id"] == device_public_id and c["status"] in ("pending", "leased"))
        return self.open_commands.get(device_public_id, 0)


# --------------------------------------------------------------------------- device communication

from app.repositories.rows import DeviceIdentity  # noqa: E402


class InMemoryDeviceCommRepository:
    """Operates on the same device records as InMemoryDeviceRepository and mirrors the SQL
    semantics of app/repositories/device_comm.py (COALESCE, old-row CASE, soft-deleted projects)."""

    def __init__(self, devices: "InMemoryDeviceRepository") -> None:
        self._devices = devices

    def _by_id(self, device_id: str) -> dict[str, Any]:
        return next(r for r in self._devices.devices.values() if r["id"] == device_id)

    async def authenticate(self, conn, *, credential_hash):
        for rec in self._devices.devices.values():
            project = self._devices._projects._rows[rec["project_public_id"]]
            if rec["credential_hash"] == credential_hash and project["deleted_at"] is None:
                return DeviceIdentity(
                    id=rec["id"], public_id=rec["public_id"], credential_hash=rec["credential_hash"],
                    declared_board=rec["declared_board"], declared_family=rec["declared_family"],
                    declared_part=rec["declared_part"],
                )
        return None

    async def record_heartbeat(self, conn, *, device_id, firmware_version, wifi_connected, fpga_connected,
                               running_fpga_version, identity):
        rec, now = self._by_id(device_id), self._devices.now
        previous_source = rec.get("identity_source")
        rec["first_seen_at"] = rec.get("first_seen_at") or now
        rec["last_seen_at"] = now
        rec.update(firmware_version=firmware_version, wifi_connected=wifi_connected,
                   fpga_connected=fpga_connected, running_fpga_version=running_fpga_version)
        if identity is not None:
            rec.update(fpga_board=identity.board, fpga_family=identity.family, fpga_part=identity.part,
                       identity_status=identity.status, identity_source=previous_source or "heartbeat")
            if previous_source is None:
                rec["identity_reported_at"] = now
        return now, now

    async def record_identity(self, conn, *, device_id, board, family, part, fpga_id, board_id, hw_revision,
                              design_version, protocol_version, identity_status):
        rec, now = self._by_id(device_id), self._devices.now
        rec.update(fpga_board=board, fpga_family=family, fpga_part=part, fpga_id=fpga_id, fpga_board_id=board_id,
                   fpga_hw_revision=hw_revision, fpga_design_version=design_version,
                   fpga_protocol_version=protocol_version, identity_source="identify",
                   identity_reported_at=now, identity_status=identity_status)
        return now


# --------------------------------------------------------------------------- commands

from datetime import timedelta as _td  # noqa: E402
from app.repositories.rows import CommandRow  # noqa: E402


class InMemoryCommandRepository:
    """Mirrors app/repositories/commands.py: same eligibility rules, same state transitions,
    time taken from InMemoryDeviceRepository.now (tests advance it to simulate lease expiry)."""

    def __init__(self, devices: "InMemoryDeviceRepository") -> None:
        self._devices = devices
        devices.command_repo = self
        self.commands: dict[str, dict[str, Any]] = {}
        self._sequence = 0

    @property
    def now(self) -> datetime:
        return self._devices.now

    def _row(self, c: dict[str, Any]) -> CommandRow:
        return CommandRow(id=c["id"], command_type=c["command_type"], payload=dict(c["payload"]), status=c["status"],
                          attempts=c["attempts"], max_attempts=c["max_attempts"],
                          lease_expires_at=c["lease_expires_at"], created_at=c["created_at"])

    async def enqueue(self, conn, *, device_public_id, command_type, payload, max_attempts):
        rec = self._devices.devices.get(device_public_id)
        if rec is None or self._devices._projects._rows[rec["project_public_id"]]["deleted_at"] is not None:
            return None
        self._sequence += 1
        command_id = f"20000000-0000-4000-8000-{self._sequence:012d}"
        self.commands[command_id] = {
            "id": command_id, "device_id": rec["id"], "device_public_id": device_public_id,
            "command_type": command_type, "payload": dict(payload), "status": "pending", "attempts": 0,
            "max_attempts": max_attempts, "available_at": self.now, "leased_at": None, "lease_expires_at": None,
            "completed_at": None, "result": None, "last_error": None,
            "created_at": self.now + _td(milliseconds=self._sequence),
        }
        return command_id

    async def expire_exhausted(self, conn, *, device_id):
        count = 0
        for c in self.commands.values():
            if (c["device_id"] == device_id and c["status"] == "leased" and c["lease_expires_at"] <= self.now
                    and c["attempts"] >= c["max_attempts"]):
                c.update(status="failed", completed_at=self.now, last_error="lease expired; max attempts exceeded")
                count += 1
        return count

    async def claim_next(self, conn, *, device_id, lease_seconds):
        in_flight = any(c["device_id"] == device_id and c["status"] == "leased" and c["lease_expires_at"] > self.now
                        for c in self.commands.values())
        if in_flight:
            return None  # at most one in-flight command per device
        eligible = [
            c for c in self.commands.values()
            if c["device_id"] == device_id and c["attempts"] < c["max_attempts"]
            and ((c["status"] == "pending" and c["available_at"] <= self.now)
                 or (c["status"] == "leased" and c["lease_expires_at"] <= self.now))
        ]
        if not eligible:
            return None
        chosen = min(eligible, key=lambda c: (c["created_at"], c["id"]))
        chosen.update(status="leased", attempts=chosen["attempts"] + 1, leased_at=self.now,
                      lease_expires_at=self.now + _td(seconds=lease_seconds))
        return self._row(chosen)

    async def get_for_device(self, conn, *, device_id, command_id):
        c = self.commands.get(command_id)
        return self._row(c) if c and c["device_id"] == device_id else None

    async def complete(self, conn, *, command_id, status, result, last_error):
        self.commands[command_id].update(status=status, completed_at=self.now, result=result, last_error=last_error)

    async def schedule_retry(self, conn, *, command_id, delay_seconds, result, last_error):
        self.commands[command_id].update(status="pending", available_at=self.now + _td(seconds=delay_seconds),
                                         leased_at=None, lease_expires_at=None, result=result, last_error=last_error)
