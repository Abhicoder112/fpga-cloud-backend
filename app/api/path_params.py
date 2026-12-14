"""Path-parameter dependencies. A malformed public ID is reported as 'not found' (404),
exactly like an ID that does not exist, so the API never distinguishes the two."""

from __future__ import annotations

from typing import Annotated

from fastapi import Depends, Path

from app.core.ids import parse_device_id, parse_project_id, parse_uuid
from app.errors import CommandNotFoundError, DeviceNotFoundError, ProjectNotFoundError


def project_id_path(
    project_id: Annotated[str, Path(description="Project ID, e.g. PRJ-000001", examples=["PRJ-000001"])],
) -> str:
    parsed = parse_project_id(project_id)
    if parsed is None:
        raise ProjectNotFoundError()
    return parsed


def device_id_path(
    device_id: Annotated[str, Path(description="Device ID, e.g. DEV-000001", examples=["DEV-000001"])],
) -> str:
    parsed = parse_device_id(device_id)
    if parsed is None:
        raise DeviceNotFoundError()
    return parsed


def command_id_path(
    command_id: Annotated[str, Path(description="Command ID (UUID) from commands/next")],
) -> str:
    parsed = parse_uuid(command_id)
    if parsed is None:
        raise CommandNotFoundError()
    return parsed


CommandIdDep = Annotated[str, Depends(command_id_path)]
ProjectIdDep = Annotated[str, Depends(project_id_path)]
DeviceIdDep = Annotated[str, Depends(device_id_path)]
