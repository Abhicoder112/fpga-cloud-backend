"""Plain row types returned by repositories. Standard library only."""

from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime


@dataclass(frozen=True)
class ProjectRow:
    id: str
    public_id: str
    name: str
    description: str | None
    device_count: int
    created_at: datetime
    updated_at: datetime


@dataclass(frozen=True)
class DeviceRow:
    """A device as read from the database. `db_now` is the database clock at read time, so
    online/offline status is computed against the same clock that wrote `last_seen_at`."""

    id: str
    public_id: str
    project_public_id: str
    name: str
    description: str | None
    esp32_model: str
    declared_fpga_board: str
    declared_fpga_family: str
    declared_fpga_part: str
    last_seen_at: datetime | None
    firmware_version: str | None
    wifi_connected: bool | None
    fpga_connected: bool | None
    running_fpga_version: str | None
    identity_status: str
    fpga_board: str | None
    fpga_family: str | None
    fpga_part: str | None
    fpga_id: str | None
    fpga_board_id: str | None
    fpga_hw_revision: str | None
    fpga_design_version: str | None
    fpga_protocol_version: str | None
    identity_source: str | None
    identity_reported_at: datetime | None
    created_at: datetime
    updated_at: datetime
    db_now: datetime


@dataclass(frozen=True)
class DeviceIdentity:
    """Result of authenticating a device credential (device-facing endpoints)."""

    id: str
    public_id: str
    credential_hash: str
    declared_board: str
    declared_family: str
    declared_part: str


@dataclass(frozen=True)
class HeartbeatIdentity:
    """Board/family/part reported in a heartbeat plus the recomputed identity status."""

    board: str
    family: str
    part: str
    status: str


@dataclass(frozen=True)
class CommandRow:
    id: str
    command_type: str
    payload: dict
    status: str
    attempts: int
    max_attempts: int
    lease_expires_at: datetime | None
    created_at: datetime
