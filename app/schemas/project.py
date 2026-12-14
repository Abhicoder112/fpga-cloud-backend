from __future__ import annotations

from pydantic import BaseModel, ConfigDict, Field, field_validator, model_validator

from app.schemas.text_rules import has_forbidden_characters
from app.schemas.types import UtcDatetime


def _check_name(value: str) -> str:
    if has_forbidden_characters(value):
        raise ValueError("must not contain control characters")
    return value


def _check_description(value: str | None) -> str | None:
    if value is None:
        return None
    if value == "":
        return None  # an empty description is stored as null
    if has_forbidden_characters(value, allow_whitespace_controls=True):
        raise ValueError("must not contain control characters")
    return value


class ProjectCreate(BaseModel):
    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str = Field(min_length=1, max_length=100, examples=["Teaching lab"])
    description: str | None = Field(default=None, max_length=500, examples=["Boolean boards for the course"])

    _name = field_validator("name")(_check_name)
    _description = field_validator("description")(_check_description)


class ProjectUpdate(BaseModel):
    """PATCH body. Omitted field = unchanged; `description: null` clears it; `name` cannot be null."""

    model_config = ConfigDict(extra="forbid", str_strip_whitespace=True)

    name: str | None = Field(default=None, min_length=1, max_length=100)
    description: str | None = Field(default=None, max_length=500)

    @field_validator("name")
    @classmethod
    def _validate_name(cls, value: str | None) -> str | None:
        return None if value is None else _check_name(value)

    _description = field_validator("description")(_check_description)

    @model_validator(mode="after")
    def _at_least_one_field(self) -> "ProjectUpdate":
        if not self.model_fields_set:
            raise ValueError("at least one of 'name' or 'description' is required")
        if "name" in self.model_fields_set and self.name is None:
            raise ValueError("'name' cannot be null")
        return self

    def changes(self) -> dict[str, str | None]:
        """Only the fields the client actually sent."""
        return {field: getattr(self, field) for field in self.model_fields_set}


class ProjectOut(BaseModel):
    id: str = Field(examples=["0b8d3f0e-3c5a-4c2e-9a77-1f4a6d2b9e11"])
    project_id: str = Field(examples=["PRJ-000001"])
    name: str
    description: str | None
    device_count: int
    created_at: UtcDatetime
    updated_at: UtcDatetime


class ProjectPage(BaseModel):
    items: list[ProjectOut]
    total: int
    limit: int
    offset: int
