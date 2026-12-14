from __future__ import annotations

from pydantic import BaseModel, Field

from app.schemas.types import UtcDatetime


class UserOut(BaseModel):
    id: str = Field(examples=["c3a2f6a0-1d46-4a8d-8f0a-5b7f7b1d2a90"])
    email: str | None = Field(default=None, examples=["student@example.edu"])
    role: str = Field(examples=["authenticated"])
    token_expires_at: UtcDatetime
