from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import SupabaseDep
from app.constants import APP_VERSION
from app.schemas.common import ErrorResponse
from app.schemas.system import HealthOut, ReadyOut
from app.schemas.types import utcnow

router = APIRouter(tags=["health"])


@router.get("/health", response_model=HealthOut, summary="Liveness check")
async def health() -> HealthOut:
    """Process is up. Touches no dependency, so it is safe for platform health checks."""
    return HealthOut(status="ok", version=APP_VERSION, time=utcnow())


@router.get(
    "/health/ready",
    response_model=ReadyOut,
    summary="Readiness check (database reachable)",
    responses={503: {"model": ErrorResponse, "description": "Database unavailable"}},
)
async def ready(gateway: SupabaseDep) -> ReadyOut:
    await gateway.ping()
    return ReadyOut(status="ready", database="ok", time=utcnow())
