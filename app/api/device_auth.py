"""Device authentication dependencies (separate from user/Supabase auth).

Only the *format* of the Authorization header is checked here, without touching the
database, so unauthenticated callers get a 401 before any body validation or SQL. The
credential itself is verified by the service inside the request's transaction, together with
the requirement that it belongs to the device named in the request."""

from __future__ import annotations

from dataclasses import dataclass
from typing import Annotated

from fastapi import Depends, Path
from fastapi.security import APIKeyHeader

from app.core.ids import parse_device_id
from app.core.security import extract_device_credential, hash_device_credential
from app.errors import InvalidDeviceCredentialError

device_scheme = APIKeyHeader(
    name="Authorization",
    scheme_name="DeviceCredential",
    auto_error=False,  # we raise our own 401 with the standard error envelope
    description="One-time device credential issued at registration: `Authorization: Device <credential>`.",
)


@dataclass(frozen=True)
class DeviceCredential:
    """SHA-256 hex digest of the presented credential. The raw value is not kept."""

    hash: str


def get_device_credential(
    authorization: Annotated[str | None, Depends(device_scheme)],
) -> DeviceCredential:
    credential = extract_device_credential(authorization)
    if credential is None:
        raise InvalidDeviceCredentialError()
    return DeviceCredential(hash=hash_device_credential(credential))


def device_id_for_device_endpoints(
    device_id: Annotated[str, Path(description="Device ID, e.g. DEV-000001", examples=["DEV-000001"])],
) -> str:
    """A malformed ID on a device endpoint is an authentication failure, not a 404."""
    parsed = parse_device_id(device_id)
    if parsed is None:
        raise InvalidDeviceCredentialError()
    return parsed


DeviceCredentialDep = Annotated[DeviceCredential, Depends(get_device_credential)]
DeviceAuthIdDep = Annotated[str, Depends(device_id_for_device_endpoints)]
