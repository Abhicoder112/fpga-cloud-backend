from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, field_validator

from app.core.device_status import compute_status
from app.repositories.rows import DeviceRow
from app.schemas.project import _check_description, _check_name
from app.schemas.types import UtcDatetime

DeviceStatus = Literal["online", "offline", "unknown"]
IdentityStatus = Literal["unreported", "matched", "partial", "mismatch"]


class DeviceCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100, examples=["Bench Boolean 1"])
    description: str | None = Field(default=None, max_length=500)
    esp32_model: str = Field(min_length=1, max_length=64, examples=["ESP32"])
    fpga_board: str = Field(min_length=1, max_length=64, examples=["RealDigital Boolean"])
    fpga_family: str | None = Field(default=None, min_length=1, max_length=64, examples=["Spartan-7"])
    fpga_part: str | None = Field(default=None, min_length=1, max_length=64, examples=["XC7S50"])

    _name = field_validator("name")(_check_name)
    _description = field_validator("description")(_check_description)


class DeclaredFpga(BaseModel):
    board: str
    family: str
    part: str


class ReportedFpga(BaseModel):
    board: str | None
    family: str | None
    part: str | None
    fpga_id: str | None
    board_id: str | None
    hw_revision: str | None
    design_version: str | None
    protocol_version: str | None
    source: Literal["heartbeat", "identify"]
    reported_at: UtcDatetime | None


class DeviceOut(BaseModel):
    id: str = Field(examples=["6f1c0a52-31c7-47d0-9e1c-6a4f2b8e0d55"])
    device_id: str = Field(examples=["DEV-000001"])
    project_id: str = Field(examples=["PRJ-000001"])
    name: str
    description: str | None
    esp32_model: str
    declared_fpga: DeclaredFpga
    status: DeviceStatus
    last_seen: UtcDatetime | None
    firmware_version: str | None
    wifi_connected: bool | None
    fpga_connected: bool | None
    running_fpga_version: str | None
    identity_status: IdentityStatus
    reported_fpga: ReportedFpga | None
    created_at: UtcDatetime
    updated_at: UtcDatetime


class DevicePage(BaseModel):
    items: list[DeviceOut]
    total: int
    limit: int
    offset: int


class CredentialOut(BaseModel):
    """Shown exactly once, in the registration response. Only its SHA-256 hash is stored."""

    value: str = Field(description="Send as `Authorization: Device <value>` from the ESP32.")
    scheme: Literal["Device"] = "Device"
    issued_at: UtcDatetime
    shown_once: Literal[True] = True


class DeviceCreateResponse(BaseModel):
    device: DeviceOut
    credential: CredentialOut


def reported_fpga_from_row(row: DeviceRow) -> ReportedFpga | None:
    if row.identity_source is None:
        return None
    return ReportedFpga(
        board=row.fpga_board,
        family=row.fpga_family,
        part=row.fpga_part,
        fpga_id=row.fpga_id,
        board_id=row.fpga_board_id,
        hw_revision=row.fpga_hw_revision,
        design_version=row.fpga_design_version,
        protocol_version=row.fpga_protocol_version,
        source=row.identity_source,  # type: ignore[arg-type]
        reported_at=row.identity_reported_at,
    )


def to_device_out(row: DeviceRow) -> DeviceOut:
    return DeviceOut(
        id=row.id,
        device_id=row.public_id,
        project_id=row.project_public_id,
        name=row.name,
        description=row.description,
        esp32_model=row.esp32_model,
        declared_fpga=DeclaredFpga(
            board=row.declared_fpga_board, family=row.declared_fpga_family, part=row.declared_fpga_part
        ),
        status=compute_status(row.last_seen_at, row.db_now),  # type: ignore[arg-type]
        last_seen=row.last_seen_at,
        firmware_version=row.firmware_version,
        wifi_connected=row.wifi_connected,
        fpga_connected=row.fpga_connected,
        running_fpga_version=row.running_fpga_version,
        identity_status=row.identity_status,  # type: ignore[arg-type]
        reported_fpga=reported_fpga_from_row(row),
        created_at=row.created_at,
        updated_at=row.updated_at,
    )


class DeviceStatusOut(BaseModel):
    device_id: str
    status: DeviceStatus
    last_seen: UtcDatetime | None
    seconds_since_last_seen: int | None
    online_threshold_seconds: int
    firmware_version: str | None
    wifi_connected: bool | None
    fpga_connected: bool | None
    running_fpga_version: str | None
    identity_status: IdentityStatus
    reported_fpga: ReportedFpga | None
    pending_commands: int
