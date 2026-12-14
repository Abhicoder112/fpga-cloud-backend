from __future__ import annotations

from typing import Any, Literal

from pydantic import BaseModel, ConfigDict, Field, StrictBool, StrictInt, field_validator

from app.schemas.text_rules import has_forbidden_characters, json_object_problem
from app.schemas.types import UtcDatetime


class CommandOut(BaseModel):
    id: str = Field(examples=["a8f2e0d4-5b9a-4f0b-8f64-3c1d2e7a9b10"])
    type: str = Field(examples=["request_identify"])
    payload: dict[str, Any]
    attempt: int = Field(description="Send this back in the acknowledgment.", examples=[1])
    max_attempts: int = Field(examples=[3])
    lease_expires_at: UtcDatetime
    created_at: UtcDatetime


class NextCommandResponse(BaseModel):
    command: CommandOut | None


class AckRequest(BaseModel):
    model_config = ConfigDict(extra="forbid")

    attempt: StrictInt = Field(ge=1, le=10, description="The `attempt` received from commands/next.")
    outcome: Literal["succeeded", "failed"]
    result: dict[str, Any] | None = None
    error_message: str | None = Field(default=None, max_length=500)
    retryable: StrictBool = Field(default=False, description="Only meaningful with outcome=failed.")

    @field_validator("result")
    @classmethod
    def _result_is_storable(cls, value: dict[str, Any] | None) -> dict[str, Any] | None:
        if value is None:
            return None
        problem = json_object_problem(value, max_bytes=4096)
        if problem:
            raise ValueError(problem)
        return value

    @field_validator("error_message")
    @classmethod
    def _message_has_no_control_characters(cls, value: str | None) -> str | None:
        if value is not None and has_forbidden_characters(value, allow_whitespace_controls=True):
            raise ValueError("must not contain control characters")
        return value


class AckResponse(BaseModel):
    success: Literal[True] = True
    command_id: str
    status: Literal["succeeded", "failed", "pending"]
    attempts: int
