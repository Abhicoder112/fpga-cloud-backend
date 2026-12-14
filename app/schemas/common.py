"""Schemas shared by every endpoint."""

from __future__ import annotations

from typing import Any

from pydantic import BaseModel, Field


class ErrorDetail(BaseModel):
    code: str = Field(examples=["project_not_found"])
    message: str = Field(examples=["Project not found."])
    details: list[dict[str, Any]] | None = None


class ErrorResponse(BaseModel):
    """Envelope returned for every non-2xx response."""

    error: ErrorDetail
    request_id: str = Field(examples=["b6c1a0c2-8f5e-4c1a-9a53-0c2f7f6d1f10"])
