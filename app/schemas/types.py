"""Reusable field types."""

from __future__ import annotations

from datetime import datetime, timezone
from typing import Annotated

from pydantic import PlainSerializer, WithJsonSchema


def _to_utc_z(value: datetime) -> str:
    if value.tzinfo is None:
        value = value.replace(tzinfo=timezone.utc)
    return value.astimezone(timezone.utc).replace(microsecond=0).isoformat().replace("+00:00", "Z")


# Serialises as "2026-12-10T12:00:00Z" (UTC, whole seconds) as promised in the API spec.
UtcDatetime = Annotated[
    datetime,
    PlainSerializer(_to_utc_z, return_type=str, when_used="json"),
    WithJsonSchema({"type": "string", "format": "date-time", "examples": ["2026-12-10T12:00:00Z"]}),
]


def utcnow() -> datetime:
    return datetime.now(timezone.utc)
