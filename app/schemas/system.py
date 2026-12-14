from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.types import UtcDatetime


class HealthOut(BaseModel):
    status: str = Field(examples=["ok"])
    version: str = Field(examples=["0.1.0"])
    time: UtcDatetime


class ReadyOut(BaseModel):
    status: str = Field(examples=["ready"])
    database: str = Field(examples=["ok"])
    time: UtcDatetime


class CommandSettingsOut(BaseModel):
    lease_seconds: int
    max_attempts: int


class FpgaBoardOut(BaseModel):
    board: str = Field(examples=["RealDigital Boolean"])
    family: str = Field(examples=["Spartan-7"])
    part: str = Field(examples=["XC7S50"])


class SupportedHardwareOut(BaseModel):
    esp32_models: list[str]
    fpga_boards: list[FpgaBoardOut]


class SystemInfoOut(BaseModel):
    name: str
    version: str
    api_version: str
    environment: str
    server_time: UtcDatetime
    heartbeat_interval_seconds: int
    online_threshold_seconds: int
    command: CommandSettingsOut
    supported_hardware: SupportedHardwareOut
