from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import CurrentUser
from app.api.responses import USER_AUTH_RESPONSES
from app.schemas.user import UserOut

router = APIRouter(prefix="/users", tags=["users"])


@router.get("/me", response_model=UserOut, summary="Current user", responses=USER_AUTH_RESPONSES)
async def read_me(user: CurrentUser) -> UserOut:
    """Identity from the verified token claims. No database access."""
    return UserOut(
        id=user.id,
        email=user.email,
        role=user.role,
        token_expires_at=user.expires_at,
    )
