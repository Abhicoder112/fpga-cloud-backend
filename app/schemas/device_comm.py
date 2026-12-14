"""Request/response bodies for the ESP32-facing endpoints (documentation/api/endpoint-schemas.md
section 5)."""

from __future__ import annotations

from typing import Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, model_validator

from app.schemas.device import DeviceStatus, IdentityStatus
from app.schemas.types import UtcDatetime

_PRINTABLE_ASCII = r"^[\x20-\x7E]+$"


def _text(max_length: int, **kwargs):
    return Field(min_length=1, max_length=max_length, pattern=_PRINTABLE_ASCII, **kwargs)


class HeartbeatRequest(BaseModel):
    """Matches the master brief. Unknown fields are IGNORED (never stored or logged) so a
    firmware upgrade that adds a field cannot make a healthy device look offline."""

    model_config = ConfigDict(extra="ignore")

    device_id: str = Field(pattern=r"^DEV-[0-9]{6,12}$", examples=["DEV-000001"])
    firmware_version: str = _text(32, examples=["1.0.0"])
    wifi_connected: StrictBool
    fpga_connected: StrictBool
    fpga_board: str | None = _text(64, default=None, examples=["RealDigital Boolean"])
    fpga_family: str | None = _text(64, default=None, examples=["Spartan-7"])
    fpga_part: str | None = _text(64, default=None, examples=["XC7S50"])
    running_fpga_version: str | None = _text(32, default=None, examples=["1.0"])

    @model_validator(mode="after")
    def _identity_fields_all_or_none(self) -> "HeartbeatRequest":
        if self.fpga_connected:
            given = [v is not None for v in (self.fpga_board, self.fpga_family, self.fpga_part)]
            if any(given) and not all(given):
                raise ValueError("fpga_board, fpga_family and fpga_part must be provided together")
        return self


class HeartbeatResponse(BaseModel):
    success: Literal[True] = True
    device_status: DeviceStatus
    last_seen: UtcDatetime


class IdentifyRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    fpga_board: str | None = _text(64, default=None, examples=["RealDigital Boolean"])
    board_id: str | None = _text(64, default=None, examples=["BOOLEAN-01"])
    fpga_family: str = _text(64, examples=["Spartan-7"])
    fpga_part: str = _text(64, examples=["XC7S50"])
    fpga_id: str | None = _text(64, default=None, examples=["0x1A2B3C4D"])
    hw_revision: str | None = _text(64, default=None, examples=["A"])
    design_version: str | None = _text(64, default=None, examples=["1.0"])
    protocol_version: str = _text(64, examples=["1"])

    @model_validator(mode="after")
    def _board_must_be_identified(self) -> "IdentifyRequest":
        if self.fpga_board is None and self.board_id is None:
            raise ValueError("at least one of fpga_board or board_id is required")
        return self


class IdentifyResponse(BaseModel):
    success: Literal[True] = True
    device_id: str
    identity_status: IdentityStatus
    recorded_at: UtcDatetime
